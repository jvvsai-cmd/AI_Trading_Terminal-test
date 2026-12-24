import uuid
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.market.indicators import round_to_tick
from app.models import Instrument, PaperOrder, Position, Quote, SystemEvent, Trade
from app.risk import get_or_create_risk_state


def estimate_charges(segment: str, turnover: float, side: str) -> float:
    """Approximate Indian equity intraday / index-option statutory + brokerage charges for paper P&L."""
    if segment == "NSE_INDEX_OPTION":
        brokerage = 20.0
        stt = turnover * 0.000625 if side == "SELL" else 0.0
        exchange_txn = turnover * 0.0005
        stamp = turnover * 0.00003 if side == "BUY" else 0.0
        gst = (brokerage + exchange_txn) * 0.18
        return round(brokerage + stt + exchange_txn + stamp + gst, 2)

    # NSE cash intraday approximation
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


def _refresh_risk_state(db: Session) -> None:
    state = get_or_create_risk_state(db)
    open_pos = db.query(Position).filter(Position.net_qty != 0).all()
    state.open_positions = len(open_pos)
    state.exposure = round(sum(p.last_price * abs(p.net_qty) for p in open_pos), 2)
    state.unrealized_pnl = round(sum(p.unrealized_pnl for p in open_pos), 2)
    state.updated_at = datetime.now(timezone.utc)


def create_paper_order(
    db: Session,
    signal,
    risk,
    price: float,
    client_order_id: str | None = None,
    signal_id: int | None = None,
    risk_audit_id: int | None = None,
) -> PaperOrder:
    """Create a simulated paper order, enforce idempotency, and update positions + risk state."""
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
        stop_price=getattr(risk, "adjusted_stop_price", None),
        charges=charges,
        status="SIMULATED",
        is_paper=True,
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    db.flush()

    # Update or create position (long-only netting support for same symbol)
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
                stop_price=getattr(risk, "adjusted_stop_price", None),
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
            pos.stop_price = getattr(risk, "adjusted_stop_price", None)
            pos.unrealized_pnl = 0.0
            pos.updated_at = now
    elif pos.side == side:
        total_qty = pos.net_qty + risk.quantity
        pos.average_price = round(
            ((pos.average_price * pos.net_qty) + (fill_price * risk.quantity)) / total_qty, 2
        )
        pos.net_qty = total_qty
        pos.last_price = fill_price
        pos.stop_price = getattr(risk, "adjusted_stop_price", pos.stop_price)
        pos.updated_at = now
    else:
        # Offsetting an existing opposite position -> realize trade
        close_qty = min(pos.net_qty, risk.quantity)
        gross = (fill_price - pos.average_price) * close_qty if pos.side == "BUY" else (pos.average_price - fill_price) * close_qty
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
            message=f"Simulated {side} {risk.quantity} {signal.symbol} @ {fill_price} (charges {charges:.2f}).",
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
    entry_turnover = pos.average_price * qty
    exit_turnover = fill_price * qty
    entry_charges = estimate_charges(pos.segment, entry_turnover, pos.side)
    exit_charges = estimate_charges(pos.segment, exit_turnover, close_side)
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
        status="SIMULATED",
        is_paper=True,
        created_at=now,
        updated_at=now,
    )
    db.add(exit_order)
    db.flush()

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
        "live_trading": False,
    }
