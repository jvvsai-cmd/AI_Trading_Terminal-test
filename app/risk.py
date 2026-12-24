from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.market.indicators import round_to_tick
from app.market.session import current_ist_trade_date
from app.models import RiskAudit, RiskState
from app.schemas import RiskCheckItem, RiskDecision, RiskRequest, Segment, SignalAction

RISK_PER_TRADE = 0.0025       # 0.25% of capital per trade
MAX_DAILY_LOSS = 0.0075       # 0.75% max daily loss
MAX_OPEN_POSITIONS = 2
MAX_CAPITAL_EXPOSURE = 0.50   # 50% max gross capital exposure


def get_or_create_risk_state(db: Session, default_capital: float = 300000.0) -> RiskState:
    today = current_ist_trade_date()
    state = db.query(RiskState).filter(RiskState.trade_date == today).first()
    if not state:
        state = RiskState(
            trade_date=today,
            available_capital=default_capital,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            exposure=0.0,
            open_positions=0,
            kill_switch=False,
        )
        db.add(state)
        db.commit()
        db.refresh(state)
    return state


def validate_signal(
    req: RiskRequest,
    daily_pnl: float = 0.0,
    open_positions: int = 0,
    current_exposure: float = 0.0,
) -> RiskDecision:
    checks: list[RiskCheckItem] = []
    risk_budget = round(req.available_capital * RISK_PER_TRADE, 2)

    def fail(rule: str, reason: str) -> RiskDecision:
        checks.append(RiskCheckItem(rule=rule, passed=False, detail=reason))
        return RiskDecision(
            approved=False,
            reason=reason,
            quantity=0,
            estimated_risk=0.0,
            risk_budget=risk_budget,
            exposure_after=round(current_exposure, 2),
            checks=checks,
        )

    # 1. Kill switch
    if req.kill_switch_active:
        return fail("kill_switch", "Kill switch is active; all new entries blocked.")
    checks.append(RiskCheckItem(rule="kill_switch", passed=True, detail="Kill switch inactive."))

    # 2. Actionable check
    if req.signal.action not in (SignalAction.BUY, SignalAction.SELL):
        return fail("actionable", "Signal is not actionable.")
    checks.append(RiskCheckItem(rule="actionable", passed=True, detail=f"Action={req.signal.action.value}."))

    # 3. Allowlist check
    if not req.is_allowlisted:
        return fail("allowlist", "Instrument/strategy not allowlisted.")
    checks.append(RiskCheckItem(rule="allowlist", passed=True, detail="Instrument/strategy allowlisted."))

    # 4. Data freshness and market session
    if not req.data_is_fresh or not req.market_is_open:
        return fail("freshness_and_session", "Stale data or market not in permitted session.")
    checks.append(RiskCheckItem(rule="freshness_and_session", passed=True, detail="Data fresh and session permitted."))

    # 5. Long-only index option rule (no naked short options)
    if req.signal.segment == Segment.INDEX_OPTION:
        if req.signal.action == SignalAction.SELL and not req.is_closing_position:
            return fail("option_long_only", "Short index options are prohibited; long-option paper mode only.")
        expiry = req.expiry or req.signal.expiry
        if expiry is not None:
            exp_utc = expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)
            if exp_utc <= datetime.now(timezone.utc):
                return fail("option_expiry", "Index option contract has expired.")
        checks.append(RiskCheckItem(rule="option_long_only", passed=True, detail="Long-option rule satisfied."))

    # 6. Max open positions
    if open_positions >= MAX_OPEN_POSITIONS:
        return fail("max_open_positions", "Maximum open positions reached.")
    checks.append(
        RiskCheckItem(rule="max_open_positions", passed=True, detail=f"{open_positions}/{MAX_OPEN_POSITIONS} open.")
    )

    # 7. Daily loss limit
    daily_loss_floor = -req.available_capital * MAX_DAILY_LOSS
    if daily_pnl <= daily_loss_floor:
        return fail("daily_loss_limit", f"Daily loss limit reached (P&L {daily_pnl:.2f} <= {daily_loss_floor:.2f}).")
    checks.append(
        RiskCheckItem(
            rule="daily_loss_limit",
            passed=True,
            detail=f"Daily P&L {daily_pnl:.2f} within limit {daily_loss_floor:.2f}.",
        )
    )

    # 8. Stop-price sanity & directional consistency
    adj_stop = round_to_tick(req.stop_price, req.tick_size)
    distance = abs(req.reference_price - adj_stop)
    if distance <= 0:
        return fail("stop_distance", "Stop must differ from reference price.")
    if req.signal.action == SignalAction.BUY and adj_stop >= req.reference_price:
        return fail("stop_direction", "BUY stop_price must be below reference_price.")
    if req.signal.action == SignalAction.SELL and adj_stop <= req.reference_price:
        return fail("stop_direction", "SELL stop_price must be above reference_price.")
    checks.append(RiskCheckItem(rule="stop_distance", passed=True, detail=f"Stop distance={distance:.2f} (tick-aligned)."))

    # 9. Deterministic position sizing & exposure cap
    raw_qty = int(risk_budget // distance)
    qty = (raw_qty // req.instrument_lot_size) * req.instrument_lot_size

    max_exposure = req.available_capital * MAX_CAPITAL_EXPOSURE
    exposure_room = max(0.0, max_exposure - current_exposure)
    affordable = int(exposure_room // req.reference_price)
    affordable = (affordable // req.instrument_lot_size) * req.instrument_lot_size
    qty = min(qty, affordable)

    if qty <= 0:
        return fail(
            "position_sizing",
            "Quantity is zero or exposure limit would be exceeded.",
        )

    estimated_risk = round(qty * distance, 2)
    exposure_after = round(current_exposure + qty * req.reference_price, 2)
    checks.append(
        RiskCheckItem(
            rule="position_sizing",
            passed=True,
            detail=f"Qty={qty} (lot={req.instrument_lot_size}), est_risk={estimated_risk:.2f}/{risk_budget:.2f}.",
        )
    )

    return RiskDecision(
        approved=True,
        reason="Approved for paper simulation only.",
        quantity=qty,
        estimated_risk=estimated_risk,
        risk_budget=risk_budget,
        exposure_after=exposure_after,
        adjusted_stop_price=adj_stop,
        checks=checks,
    )


def persist_risk_audit(db: Session, req: RiskRequest, decision: RiskDecision) -> RiskAudit:
    audit = RiskAudit(
        signal_id=req.signal_id,
        symbol=req.signal.symbol,
        approved=decision.approved,
        reason=decision.reason,
        quantity=decision.quantity,
        estimated_risk=decision.estimated_risk,
        risk_budget=decision.risk_budget,
        reference_price=req.reference_price,
        stop_price=decision.adjusted_stop_price or req.stop_price,
        checks_json=[c.model_dump() for c in decision.checks],
    )
    db.add(audit)
    db.commit()
    db.refresh(audit)
    return audit
