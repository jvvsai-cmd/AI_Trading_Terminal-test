import uuid
from datetime import datetime, time, timezone
from sqlalchemy.orm import Session
from app.execution.state_machine import OrderStatus, transition_order
from app.market.indicators import round_to_tick
from app.market.session import IST
from app.models import Instrument, PaperOrder, Position, Quote, SystemEvent, Trade
from app.risk import MAX_DAILY_LOSS, get_or_create_risk_state

EOD_SQUARE_OFF_TIME = time(15, 15)


def estimate_charges(segment: str, turnover: float, side: str) -> float:
    """Approximate Indian equity intraday / index-option statutory + brokerage charges for paper P&L."""
    if segment == "NSE_INDEX_OPTION":
        brokerage = 20.0
        stt = turnover * 0.000625 if side == "SELL" else 0.0
        exchange_txn = turnover * 0.0005
        stamp = turnover * 0.00003 if side == "BUY" else 0.0
        gst = (brokerage + exchange_txn) * 0.18
        return round(brokerage + stt + exchange_txn + stamp + gst, 2)

    brokerage = min(20.0, turnover * 0.0003)
    stt = turnover * 0.00025 if side == "SELL" else 0.0
    exchange_txn = turnover * 0.0000325
    stamp = turnover * 0.00003 if side == "BUY" else 0.0
    gst = (brokerage + exchange_txn) * 0.18
    return round(brokerage + stt + exchange_txn + stamp + gst, 2)


def _apply_slippage(price: float, side: str, segment: str, tick_size: float = 0.05) -> float:
    slip_pct = 0.0002 if segment == "NSE_CASH" else 0.0015
    adj = price * (1.0 + slip_pct) if side == "BUY" else price * (1.0 - slip_pct)
    return max(tick_size, round_to_tick(adj, tick_size))


def _refresh_risk_state(db: Session) -> dict:
    """Recompute open positions, exposure, unrealized P&L, and auto-trigger kill switch if limit breached."""
    state = get_or_create_risk_state(db)
    open_pos = db.query(Position).filter(Position.net_qty != 0).all()
    state.open_positions = len(open_pos)
    state.exposure = round(sum(p.last_price * abs(p.net_qty) for p in open_pos), 2)
    state.unrealized_pnl = round(sum(p.unrealized_pnl for p in open_pos), 2)
    now = datetime.now(timezone.utc)
    state.updated_at = now

    daily_pnl = round(state.realized_pnl + state.unrealized_pnl, 2)
    loss_floor = round(-state.available_capital * MAX_DAILY_LOSS, 2)
    auto_killed = False
    if not state.kill_switch and daily_pnl <= loss_floor:
        state.kill_switch = True
        state.kill_switch_reason = (
            f"AUTO: Daily loss limit breached (P&L {daily_pnl:.2f} <= {loss_floor:.2f})."
        )
        auto_killed = True
        db.add(
            SystemEvent(
                severity="CRITICAL",
                component="risk_control",
                event_type="KILL_SWITCH_AUTO_TRIGGERED",
                message=state.kill_switch_reason,
                metadata_json={"daily_pnl": daily_pnl, "loss_floor": loss_floor, "live_trading": False},
            )
        )
    return {"daily_pnl": daily_pnl, "loss_floor": loss_floor, "auto_killed": auto_killed}


def _compute_default_target(price: float, stop_price: float | None, side: str, tick: float) -> float | None:
    if stop_price is None:
        return None
    dist = abs(price - stop_price)
    if dist <= 0:
        return None
    raw = price + dist * 2.0 if side == "BUY" else max(tick, price - dist * 2.0)
    return round_to_tick(raw, tick)


def create_paper_order(
    db: Session,
    signal,
    risk,
    price: float,
    client_order_id: str | None = None,
    signal_id: int | None = None,
    risk_audit_id: int | None = None,
    target_price: float | None = None,
) -> PaperOrder:
    """Create a simulated paper order driven through OrderStatus state machine (PENDING -> OPEN -> FILLED)."""
    if not risk.approved or risk.quantity <= 0:
        raise ValueError("Risk engine rejected signal.")

    idem_key = client_order_id or f"PAPER-{uuid.uuid4().hex[:16].upper()}"
    existing = db.query(PaperOrder).filter(PaperOrder.client_order_id == idem_key).first()
    if existing:
        return existing

    inst = db.query(Instrument).filter(Instrument.symbol == signal.symbol).first()
    tick = inst.tick_size if inst else 0.05
    side = signal.action.value
    segment = signal.segment.value
    fill_price = _apply_slippage(price, side, segment, tick)
    turnover = fill_price * risk.quantity
    charges = estimate_charges(segment, turnover, side)
    stop_p = getattr(risk, "adjusted_stop_price", None)
    tgt_p = target_price if target_price is not None else _compute_default_target(fill_price, stop_p, side, tick)
    now = datetime.now(timezone.utc)

    order = PaperOrder(
        client_order_id=idem_key,
        broker_order_id=f"SIM-{uuid.uuid4().hex[:10].upper()}",
        signal_id=signal_id,
        risk_audit_id=risk_audit_id,
        instrument_id=inst.id if inst else None,
        symbol=signal.symbol,
        segment=segment,
        side=side,
        order_type="MARKET_SIM",
        quantity=risk.quantity,
        reference_price=price,
        fill_price=fill_price,
        stop_price=stop_p,
        target_price=tgt_p,
        charges=charges,
        status=OrderStatus.PENDING.value,
        is_paper=True,
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    db.flush()

    # Drive through explicit validated order state machine.
    transition_order(db, order, OrderStatus.OPEN, reason="Accepted by paper simulator")
    transition_order(db, order, OrderStatus.FILLED, reason=f"Simulated fill @ {fill_price}")

    # Update or create position
    pos = db.query(Position).filter(Position.symbol == signal.symbol).first()
    if pos is None or pos.net_qty == 0:
        if pos is None:
            pos = Position(
                instrument_id=inst.id if inst else None,
                symbol=signal.symbol,
                segment=segment,
                side=side,
                net_qty=risk.quantity,
                average_price=fill_price,
                last_price=fill_price,
                stop_price=stop_p,
                target_price=tgt_p,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                updated_at=now,
            )
            db.add(pos)
        else:
            pos.side = side
            pos.net_qty = risk.quantity
            pos.average_price = fill_price
            pos.last_price = fill_price
            pos.stop_price = stop_p
            pos.target_price = tgt_p
            pos.unrealized_pnl = 0.0
            pos.updated_at = now
    elif pos.side == side:
        total_qty = pos.net_qty + risk.quantity
        pos.average_price = round(
            ((pos.average_price * pos.net_qty) + (fill_price * risk.quantity)) / total_qty, 2
        )
        pos.net_qty = total_qty
        pos.last_price = fill_price
        pos.stop_price = stop_p if stop_p is not None else pos.stop_price
        pos.target_price = tgt_p if tgt_p is not None else pos.target_price
        pos.updated_at = now
    else:
        close_qty = min(pos.net_qty, risk.quantity)
        gross = (
            (fill_price - pos.average_price) * close_qty
            if pos.side == "BUY"
            else (pos.average_price - fill_price) * close_qty
        )
        net_pnl = round(gross - charges, 2)
        db.add(
            Trade(
                entry_order_id=None,
                exit_order_id=order.id,
                instrument_id=inst.id if inst else None,
                symbol=pos.symbol,
                segment=pos.segment,
                side=pos.side,
                quantity=close_qty,
                entry_price=pos.average_price,
                exit_price=fill_price,
                gross_pnl=round(gross, 2),
                charges=charges,
                net_pnl=net_pnl,
                exit_reason="OPPOSING_ORDER_OFFSET",
                closed_at=now,
            )
        )
        pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
        pos.net_qty -= close_qty
        if pos.net_qty == 0:
            pos.unrealized_pnl = 0.0
        state = get_or_create_risk_state(db)
        state.realized_pnl = round(state.realized_pnl + net_pnl, 2)

    db.add(
        SystemEvent(
            severity="INFO",
            component="paper_execution",
            event_type="PAPER_ORDER_SIMULATED",
            message=f"Filled {side} {risk.quantity} {signal.symbol} @ {fill_price} (SL={stop_p}, TGT={tgt_p}, charges={charges:.2f}).",
            metadata_json={"client_order_id": idem_key, "live_trading": False},
        )
    )
    _refresh_risk_state(db)
    db.commit()
    db.refresh(order)
    return order


def close_paper_position(
    db: Session,
    position_id: int,
    exit_price: float | None = None,
    reason: str = "MANUAL_PAPER_SQUARE_OFF",
) -> dict:
    pos = db.get(Position, position_id)
    if not pos or pos.net_qty <= 0:
        raise ValueError("Open position not found.")

    inst = db.query(Instrument).filter(Instrument.symbol == pos.symbol).first()
    tick = inst.tick_size if inst else 0.05
    if exit_price is None:
        quote = (
            db.query(Quote)
            .filter(Quote.instrument_id == inst.id)
            .order_by(Quote.timestamp.desc())
            .first()
            if inst
            else None
        )
        exit_price = quote.ltp if quote else pos.last_price

    close_side = "SELL" if pos.side == "BUY" else "BUY"
    fill_price = _apply_slippage(exit_price, close_side, pos.segment, tick)
    qty = pos.net_qty
    entry_charges = estimate_charges(pos.segment, pos.average_price * qty, pos.side)
    exit_charges = estimate_charges(pos.segment, fill_price * qty, close_side)
    total_charges = round(entry_charges + exit_charges, 2)

    gross_pnl = (
        (fill_price - pos.average_price) * qty
        if pos.side == "BUY"
        else (pos.average_price - fill_price) * qty
    )
    gross_pnl = round(gross_pnl, 2)
    net_pnl = round(gross_pnl - total_charges, 2)
    now = datetime.now(timezone.utc)

    idem_key = f"CLOSE-{uuid.uuid4().hex[:14].upper()}"
    exit_order = PaperOrder(
        client_order_id=idem_key,
        broker_order_id=f"SIM-{uuid.uuid4().hex[:10].upper()}",
        instrument_id=inst.id if inst else None,
        symbol=pos.symbol,
        segment=pos.segment,
        side=close_side,
        order_type="MARKET_SIM",
        quantity=qty,
        reference_price=exit_price,
        fill_price=fill_price,
        charges=exit_charges,
        status=OrderStatus.PENDING.value,
        is_paper=True,
        created_at=now,
        updated_at=now,
    )
    db.add(exit_order)
    db.flush()
    transition_order(db, exit_order, OrderStatus.OPEN, reason=reason)
    transition_order(db, exit_order, OrderStatus.FILLED, reason=f"Exit fill @ {fill_price}")

    trade = Trade(
        exit_order_id=exit_order.id,
        instrument_id=inst.id if inst else None,
        symbol=pos.symbol,
        segment=pos.segment,
        side=pos.side,
        quantity=qty,
        entry_price=pos.average_price,
        exit_price=fill_price,
        gross_pnl=gross_pnl,
        charges=total_charges,
        net_pnl=net_pnl,
        exit_reason=reason,
        closed_at=now,
    )
    db.add(trade)

    pos.net_qty = 0
    pos.last_price = fill_price
    pos.unrealized_pnl = 0.0
    pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
    pos.updated_at = now

    state = get_or_create_risk_state(db)
    state.realized_pnl = round(state.realized_pnl + net_pnl, 2)

    db.add(
        SystemEvent(
            severity="INFO",
            component="paper_execution",
            event_type="PAPER_POSITION_CLOSED",
            message=f"Closed {pos.side} {qty} {pos.symbol} @ {fill_price} | gross={gross_pnl:.2f} charges={total_charges:.2f} net={net_pnl:.2f} ({reason}).",
            metadata_json={"trade_symbol": pos.symbol, "reason": reason, "live_trading": False},
        )
    )
    _refresh_risk_state(db)
    db.commit()
    db.refresh(trade)
    return {
        "trade_id": trade.id,
        "exit_order_id": exit_order.id,
        "symbol": trade.symbol,
        "quantity": trade.quantity,
        "entry_price": trade.entry_price,
        "exit_price": trade.exit_price,
        "gross_pnl": trade.gross_pnl,
        "charges": trade.charges,
        "net_pnl": trade.net_pnl,
        "exit_reason": trade.exit_reason,
        "live_trading": False,
    }


def evaluate_open_exits(
    db: Session,
    now_utc: datetime | None = None,
    force_eod_cutoff: bool = False,
) -> dict:
    """Monitor open paper positions for stop-loss hit, target hit, EOD auto-square-off, and daily-loss kill switch."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    eod_due = force_eod_cutoff or (now_ist.weekday() < 5 and now_ist.time() >= EOD_SQUARE_OFF_TIME and now_ist.time() <= time(15, 35))

    open_positions = db.query(Position).filter(Position.net_qty > 0).all()
    closed_trades: list[dict] = []

    for pos in open_positions:
        reason: str | None = None
        if pos.stop_price is not None:
            if pos.side == "BUY" and pos.last_price <= pos.stop_price:
                reason = "STOP_LOSS_HIT"
            elif pos.side == "SELL" and pos.last_price >= pos.stop_price:
                reason = "STOP_LOSS_HIT"

        if reason is None and pos.target_price is not None:
            if pos.side == "BUY" and pos.last_price >= pos.target_price:
                reason = "TARGET_HIT"
            elif pos.side == "SELL" and pos.last_price <= pos.target_price:
                reason = "TARGET_HIT"

        if reason is None and eod_due:
            reason = "EOD_AUTO_SQUARE_OFF"

        if reason:
            closed_trades.append(close_paper_position(db, pos.id, exit_price=pos.last_price, reason=reason))

    risk_check = _refresh_risk_state(db)
    db.commit()
    return {
        "checked_at": now.isoformat(),
        "eod_cutoff_active": eod_due,
        "exits_triggered": len(closed_trades),
        "closed_trades": closed_trades,
        "kill_switch_auto_triggered": risk_check["auto_killed"],
        "daily_pnl": risk_check["daily_pnl"],
    }
