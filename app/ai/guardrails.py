import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from pydantic import ValidationError
from sqlalchemy.orm import Session
from app.config import settings
from app.models import AIDecision, Instrument, Strategy, SystemEvent
from app.schemas import AIProposalPayload, FORBIDDEN_AI_FIELDS, Segment, SignalAction

PROMPT_VERSION = "v1.0-strict-proposal"


def compute_input_hash(market_context: dict[str, Any]) -> str:
    canonical = json.dumps(market_context, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_no_trade_payload(
    market_context: dict[str, Any],
    rationale: str,
    invalidation_condition: str = "Re-evaluate on next 5m cycle",
) -> dict[str, Any]:
    return {
        "action": SignalAction.NO_TRADE.value,
        "symbol": market_context.get("symbol", "UNKNOWN"),
        "segment": market_context.get("segment", Segment.CASH.value),
        "strategy": (market_context.get("allowlisted_strategies") or ["NONE"])[0],
        "rationale": rationale[:1000],
        "invalidation_condition": invalidation_condition[:500],
        "source_timestamp": market_context.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        "expiry": market_context.get("expiry"),
        "underlying": market_context.get("underlying"),
        "strike": market_context.get("strike"),
        "option_type": market_context.get("option_type"),
        "timeframe": market_context.get("timeframe", "5m"),
        "confidence": None,
    }


def validate_ai_output(
    raw_output: dict[str, Any],
    market_context: dict[str, Any],
    db: Session,
    now_utc: datetime | None = None,
) -> tuple[bool, AIProposalPayload | None, str | None]:
    """Validate raw AI JSON strictly against contract, instrument master, allowlist & option rules."""
    now = now_utc or datetime.now(timezone.utc)

    if not isinstance(raw_output, dict):
        return False, None, "Malformed AI output: expected JSON object."

    # 1. Explicit check for forbidden sizing / execution fields
    forbidden_present = sorted(set(raw_output.keys()) & FORBIDDEN_AI_FIELDS)
    if forbidden_present:
        return False, None, f"Forbidden AI fields rejected: {', '.join(forbidden_present)}."

    # 2. Strict Pydantic schema check (extra="forbid")
    try:
        proposal = AIProposalPayload.model_validate(raw_output)
    except ValidationError as exc:
        return False, None, f"AI schema validation failed: {exc.errors()[0]['msg']}"

    # 3. Allow NO_TRADE / HOLD through cleanly if symbol matches context
    if proposal.action in (SignalAction.NO_TRADE, SignalAction.HOLD):
        if proposal.symbol != str(market_context.get("symbol", "")).upper():
            return False, None, "Mismatched instrument symbol in AI output."
        return True, proposal, None

    # 4. Exact instrument match & master verification
    expected_symbol = str(market_context.get("symbol", "")).upper()
    if proposal.symbol != expected_symbol:
        return False, None, f"Mismatched symbol: got {proposal.symbol}, expected {expected_symbol}."

    inst = db.query(Instrument).filter(Instrument.symbol == proposal.symbol).first()
    if not inst:
        return False, None, f"Unknown instrument: {proposal.symbol}."
    if inst.trading_status != "ACTIVE":
        return False, None, f"Instrument not active: {inst.trading_status}."
    if not inst.is_allowlisted:
        return False, None, f"Instrument {proposal.symbol} is not allowlisted."
    if proposal.segment.value != inst.segment:
        return False, None, f"Segment mismatch: got {proposal.segment.value}, expected {inst.segment}."

    # 5. Strategy allowlist & segment match
    strat = db.query(Strategy).filter(Strategy.id == proposal.strategy).first()
    if not strat or not strat.enabled:
        return False, None, f"Strategy {proposal.strategy} is not allowlisted or enabled."
    if strat.segment != inst.segment:
        return False, None, f"Strategy {proposal.strategy} is not permitted for segment {inst.segment}."

    # 6. Timestamp freshness & future expiry
    src_ts = _to_utc(proposal.source_timestamp)
    if not src_ts or (now - src_ts).total_seconds() > settings.stale_data_seconds:
        return False, None, "Stale AI proposal source_timestamp."

    inst_expiry = _to_utc(inst.expiry)
    prop_expiry = _to_utc(proposal.expiry)
    if inst_expiry is not None:
        if inst_expiry <= now:
            return False, None, "Instrument expiry has already passed."
        if prop_expiry is None or abs((prop_expiry - inst_expiry).total_seconds()) > 60:
            return False, None, "Mismatched or missing option expiry."

    # 7. Option-specific validation (LONG ONLY)
    if inst.segment == Segment.INDEX_OPTION.value:
        if proposal.action == SignalAction.SELL:
            return False, None, "Short index options are strictly prohibited (long-only paper mode)."
        if proposal.option_type != inst.option_type:
            return False, None, f"Option type mismatch: got {proposal.option_type}, expected {inst.option_type}."
        if proposal.strike is None or inst.strike is None or abs(proposal.strike - inst.strike) > 0.01:
            return False, None, f"Strike mismatch: got {proposal.strike}, expected {inst.strike}."
        if proposal.underlying and inst.underlying and proposal.underlying.upper() != inst.underlying.upper():
            return False, None, f"Underlying mismatch: got {proposal.underlying}, expected {inst.underlying}."

    return True, proposal, None


def record_ai_decision(
    db: Session,
    model_name: str,
    market_context: dict[str, Any],
    raw_output: dict[str, Any],
    accepted: bool,
    rejection_reason: str | None,
    proposal: AIProposalPayload | None,
) -> AIDecision:
    input_hash = compute_input_hash(market_context)
    action = proposal.action.value if proposal else SignalAction.NO_TRADE.value
    rationale = (
        proposal.rationale
        if proposal
        else (rejection_reason or raw_output.get("rationale") or "Rejected -> defaulted to NO_TRADE")
    )
    decision = AIDecision(
        model=model_name,
        prompt_version=PROMPT_VERSION,
        input_hash=input_hash,
        regime=(market_context.get("market_regime") or {}).get("regime"),
        symbol=market_context.get("symbol"),
        strategy_id=proposal.strategy if proposal else raw_output.get("strategy"),
        action=action,
        accepted=accepted,
        rejection_reason=rejection_reason,
        rationale=str(rationale)[:1000],
        output_json=raw_output,
    )
    db.add(decision)
    if not accepted:
        db.add(
            SystemEvent(
                severity="WARNING",
                component="ai_guardrails",
                event_type="AI_OUTPUT_REJECTED",
                message=f"AI output rejected for {market_context.get('symbol')}: {rejection_reason}",
                metadata_json={"input_hash": input_hash, "model": model_name},
            )
        )
    db.commit()
    db.refresh(decision)
    return decision
