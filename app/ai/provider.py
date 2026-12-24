from typing import Any, Protocol
import requests
from app.ai.guardrails import PROMPT_VERSION, build_no_trade_payload
from app.config import settings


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

    Strictly obeys the AI contract: never sets quantity, leverage, stop price, or broker params.
    """

    model_name = "paper-deterministic-v1"

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]:
        symbol = market_context["symbol"]
        segment = market_context["segment"]
        ind = market_context["indicators"]
        ltp = float(market_context["quote"]["ltp"])
        vwap = ind.get("vwap")
        ema9 = ind.get("ema9")
        ema21 = ind.get("ema21")
        rsi14 = ind.get("rsi14")
        vol_ratio = ind.get("volume_ratio") or 1.0
        allowed = market_context.get("allowlisted_strategies") or []

        if not market_context.get("is_allowlisted"):
            return build_no_trade_payload(market_context, f"{symbol} is not allowlisted.")
        if not market_context.get("data_is_fresh"):
            return build_no_trade_payload(market_context, f"Market data for {symbol} is stale.")
        if not market_context.get("not_expired"):
            return build_no_trade_payload(market_context, f"Contract {symbol} is expired.")
        if not allowed:
            return build_no_trade_payload(market_context, f"No allowlisted strategy available for {segment}.")

        action = "NO_TRADE"
        strategy = allowed[0]
        rationale = f"No high-conviction 5m setup on {symbol} (LTP={ltp}, VWAP={vwap}, RSI={rsi14})."
        invalidation = "Wait for price/VWAP alignment with EMA9/21 trend confirmation."
        confidence = 0.35

        if segment == "NSE_CASH":
            bullish = bool(vwap and ltp > vwap and ema9 and ema21 and ema9 > ema21)
            bearish = bool(vwap and ltp < vwap and ema9 and ema21 and ema9 < ema21)
            if bullish and ltp > ind["orb_high"] and "ORB_MOMENTUM" in allowed:
                action = "BUY"
                strategy = "ORB_MOMENTUM"
                confidence = min(0.85, round(0.58 + (vol_ratio - 1.0) * 0.15, 2))
                rationale = (
                    f"5m ORB breakout above {ind['orb_high']} with price {ltp} > VWAP {vwap}, "
                    f"EMA9 {ema9} > EMA21 {ema21}, vol ratio {vol_ratio}x."
                )
                invalidation = f"5m close back below VWAP ({vwap}) or opening range high ({ind['orb_high']})."
            elif bullish and "VWAP_BREAKOUT" in allowed:
                action = "BUY"
                strategy = "VWAP_BREAKOUT"
                confidence = min(0.80, round(0.55 + (vol_ratio - 1.0) * 0.12, 2))
                rationale = (
                    f"Price {ltp} holds above VWAP {vwap} with bullish EMA alignment "
                    f"(EMA9 {ema9} > EMA21 {ema21}, RSI {rsi14})."
                )
                invalidation = f"5m close below VWAP ({vwap}) or EMA21 ({ema21})."
            elif bearish and (rsi14 is None or rsi14 < 48) and "VWAP_BREAKOUT" in allowed:
                action = "SELL"
                strategy = "VWAP_BREAKOUT"
                confidence = 0.60
                rationale = (
                    f"Bearish structure: price {ltp} < VWAP {vwap}, EMA9 {ema9} < EMA21 {ema21}, "
                    f"RSI {rsi14}."
                )
                invalidation = f"5m close above VWAP ({vwap})."
        else:
            # NSE index options: LONG ONLY. Never emit SELL.
            if vwap and ltp > vwap and ema9 and ema21 and ema9 > ema21:
                action = "BUY"
                strategy = "LONG_OPTION_MOMENTUM"
                confidence = 0.64
                rationale = (
                    f"Long-only option momentum: {symbol} premium {ltp} > VWAP {vwap}, "
                    f"EMA9 {ema9} > EMA21 {ema21}, vol ratio {vol_ratio}x."
                )
                invalidation = f"Option premium closes below VWAP ({vwap}) on 5m bar."
            else:
                rationale = (
                    f"Long-option filter waiting for premium > VWAP ({vwap}) & EMA9 > EMA21 "
                    f"on {symbol} (short options prohibited)."
                )

        return {
            "action": action,
            "symbol": symbol,
            "segment": segment,
            "strategy": strategy,
            "rationale": rationale,
            "invalidation_condition": invalidation,
            "source_timestamp": market_context["timestamp"],
            "expiry": market_context.get("expiry"),
            "underlying": market_context.get("underlying"),
            "strike": market_context.get("strike"),
            "option_type": market_context.get("option_type"),
            "timeframe": market_context.get("timeframe", "5m"),
            "confidence": confidence,
        }


class HttpAIProvider:
    """OpenAI-compatible JSON-mode proposal adapter with strict timeout & NO_TRADE fallback."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 8.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model
        self.timeout = timeout

    def propose_signal_raw(self, market_context: dict[str, Any]) -> dict[str, Any]:
        import json

        system_prompt = (
            f"You are a proposal-only trading analyst ({PROMPT_VERSION}). "
            "Respond ONLY with valid JSON containing keys: action (BUY|SELL|HOLD|NO_TRADE), "
            "symbol, segment, strategy, rationale, invalidation_condition, source_timestamp, "
            "expiry, underlying, strike, option_type, timeframe, confidence. "
            "NEVER output quantity, qty, leverage, stop_distance, stop_price, or broker parameters. "
            "For NSE_INDEX_OPTION, only BUY (long option) or NO_TRADE is allowed."
        )
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model_name,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": json.dumps(market_context, default=str)},
                    ],
                },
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
