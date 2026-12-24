import json
from typing import Any, Protocol
import requests
from app.ai.guardrails import PROMPT_VERSION, build_no_trade_payload
from app.config import settings

# OpenAI Structured Outputs strict JSON Schema — strictly forbids sizing or broker fields.
OPENAI_PROPOSAL_JSON_SCHEMA: dict[str, Any] = {
    "name": "ai_trading_proposal",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "action",
            "symbol",
            "segment",
            "strategy",
            "rationale",
            "invalidation_condition",
            "source_timestamp",
            "expiry",
            "underlying",
            "strike",
            "option_type",
            "timeframe",
            "confidence",
        ],
        "properties": {
            "action": {"type": "string", "enum": ["BUY", "SELL", "HOLD", "NO_TRADE"]},
            "symbol": {"type": "string"},
            "segment": {"type": "string", "enum": ["NSE_CASH", "NSE_INDEX_OPTION"]},
            "strategy": {"type": "string"},
            "rationale": {"type": "string"},
            "invalidation_condition": {"type": "string"},
            "source_timestamp": {"type": "string"},
            "expiry": {"type": ["string", "null"]},
            "underlying": {"type": ["string", "null"]},
            "strike": {"type": ["number", "null"]},
            "option_type": {"type": ["string", "null"], "enum": ["CE", "PE", None]},
            "timeframe": {"type": "string"},
            "confidence": {"type": ["number", "null"]},
        },
    },
}


class AIProvider(Protocol):
    model_name: str

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]: ...


class DisabledAIProvider:
    """Safe default when no AI provider is configured: always proposes NO_TRADE."""

    model_name = "disabled-no-trade"

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]:
        return build_no_trade_payload(
            market_context,
            rationale="AI provider is disabled (AI_PROVIDER=none); defaulting safely to NO_TRADE.",
        )


class MockPaperAIProvider:
    """Deterministic local evaluator for paper/shadow testing without an external LLM key.

    Reuses the standalone strategy engine and respects market regime classification.
    Strictly obeys the AI contract: never sets quantity, leverage, stop price, or broker params.
    """

    model_name = "paper-deterministic-v1"

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]:
        from app.strategies.engine import pick_best_strategy

        symbol = market_context["symbol"]
        segment = market_context["segment"]
        ind = market_context["indicators"]
        regime = (market_context.get("market_regime") or {}).get("regime", "RANGING")
        allowed = market_context.get("allowlisted_strategies") or []

        if not market_context.get("is_allowlisted"):
            return build_no_trade_payload(market_context, f"{symbol} is not allowlisted.")
        if not market_context.get("data_is_fresh"):
            return build_no_trade_payload(market_context, f"Market data for {symbol} is stale.")
        if not market_context.get("not_expired"):
            return build_no_trade_payload(market_context, f"Contract {symbol} is expired.")
        if not allowed:
            return build_no_trade_payload(market_context, f"No allowlisted strategy available for {segment}.")
        if regime == "LOW_LIQUIDITY":
            return build_no_trade_payload(
                market_context, f"Regime={regime}: spread too wide on {symbol}; defaulting to NO_TRADE."
            )

        best = pick_best_strategy(market_context)
        action = best.action
        # Enforce long-only safety on index options at proposal time too.
        if segment == "NSE_INDEX_OPTION" and action == "SELL":
            action = "NO_TRADE"

        if action == "NO_TRADE":
            rationale = (
                f"[{regime}] No high-conviction 5m setup on {symbol}: "
                f"{'; '.join(best.reasons) or 'waiting for confirmation'}."
            )
            invalidation = "Wait for VWAP/EMA alignment inside a liquid regime."
        else:
            rationale = f"[{regime}] {best.strategy_id} proposal on {symbol}: {'; '.join(best.reasons)}."
            invalidation = f"5m close invalidating VWAP ({ind.get('vwap')}) or EMA21 ({ind.get('ema21')})."

        return {
            "action": action,
            "symbol": symbol,
            "segment": segment,
            "strategy": best.strategy_id if best.strategy_id != "NONE" else allowed[0],
            "rationale": rationale[:1000],
            "invalidation_condition": invalidation[:500],
            "source_timestamp": market_context["timestamp"],
            "expiry": market_context.get("expiry"),
            "underlying": market_context.get("underlying"),
            "strike": market_context.get("strike"),
            "option_type": market_context.get("option_type"),
            "timeframe": market_context.get("timeframe", "5m"),
            "confidence": best.confidence,
        }


class HttpAIProvider:
    """OpenAI-compatible structured-output client with strict timeout & NO_TRADE fallback."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 8.0, use_strict_schema: bool = True):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model
        self.timeout = timeout
        self.use_strict_schema = use_strict_schema

    def build_request_body(self, market_context: dict[str, Any]) -> dict[str, Any]:
        system_prompt = (
            f"You are a proposal-only trading analyst ({PROMPT_VERSION}). "
            "Respect market_regime and allowlisted_strategies. "
            "Respond strictly matching the JSON schema. "
            "NEVER output quantity, qty, leverage, stop_distance, stop_price, or broker parameters. "
            "For NSE_INDEX_OPTION, only BUY (long option) or NO_TRADE is allowed."
        )
        response_format = (
            {"type": "json_schema", "json_schema": OPENAI_PROPOSAL_JSON_SCHEMA}
            if self.use_strict_schema
            else {"type": "json_object"}
        )
        return {
            "model": self.model_name,
            "temperature": 0.1,
            "response_format": response_format,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(market_context, default=str)},
            ],
        }

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=self.build_request_body(market_context),
                timeout=self.timeout,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            return json.loads(content)
        except Exception as exc:
            return build_no_trade_payload(
                market_context,
                rationale=f"AI provider timeout/error ({type(exc).__name__}); defaulted safely to NO_TRADE.",
            )


def get_ai_provider(override: str | None = None) -> AIProvider:
    mode = (override or settings.ai_provider or "none").strip().lower()
    if mode == "mock":
        return MockPaperAIProvider()
    if mode == "http" and settings.ai_base_url and settings.ai_api_key and settings.ai_model:
        return HttpAIProvider(
            base_url=settings.ai_base_url,
            api_key=settings.ai_api_key,
            model=settings.ai_model,
            timeout=settings.ai_timeout_seconds,
        )
    return DisabledAIProvider()
