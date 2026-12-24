from datetime import datetime, timezone
from typing import Any
from sqlalchemy.orm import Session
from app.market.indicators import spread_pct
from app.models import Instrument, Quote


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def select_option_contracts(
    db: Session,
    underlying: str,
    spot_price: float,
    direction: str = "BULLISH",
    max_spread_pct: float = 1.5,
    min_dte_days: int = 0,
    min_volume: int = 1000,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Select ranked LONG-ONLY NSE index option contracts for an underlying and direction.

    BULLISH -> CE (long call)
    BEARISH -> PE (long put)
    Short options are never returned.
    """
    now = now_utc or datetime.now(timezone.utc)
    norm_under = underlying.strip().upper()
    norm_dir = direction.strip().upper()
    if norm_dir not in ("BULLISH", "BEARISH"):
        raise ValueError("direction must be BULLISH or BEARISH")

    target_type = "CE" if norm_dir == "BULLISH" else "PE"
    rows = (
        db.query(Instrument)
        .filter(
            Instrument.segment == "NSE_INDEX_OPTION",
            Instrument.underlying == norm_under,
            Instrument.option_type == target_type,
        )
        .order_by(Instrument.expiry, Instrument.strike)
        .all()
    )

    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for inst in rows:
        reasons: list[str] = []
        exp = _to_utc(inst.expiry)
        dte_days = ((exp - now).total_seconds() / 86400.0) if exp else -1.0

        quote = (
            db.query(Quote)
            .filter(Quote.instrument_id == inst.id)
            .order_by(Quote.timestamp.desc())
            .first()
        )
        bid = quote.bid if quote else 0.0
        ask = quote.ask if quote else 0.0
        ltp = quote.ltp if quote else 0.0
        vol = quote.volume if quote else 0
        sp = spread_pct(bid, ask) if (bid > 0 and ask > 0) else 999.0

        if inst.trading_status != "ACTIVE":
            reasons.append(f"Status={inst.trading_status}")
        if not inst.is_allowlisted:
            reasons.append("Not allowlisted")
        if exp is None or exp <= now:
            reasons.append("Contract expired")
        elif dte_days < min_dte_days:
            reasons.append(f"DTE {dte_days:.1f}d < min {min_dte_days}d")
        if sp > max_spread_pct:
            reasons.append(f"Spread {sp:.2f}% > max {max_spread_pct:.2f}%")
        if vol < min_volume:
            reasons.append(f"Volume {vol} < min {min_volume}")

        strike = float(inst.strike or 0.0)
        strike_distance = round(abs(strike - spot_price), 2)
        if target_type == "CE":
            moneyness = "ATM" if strike_distance <= 150 else ("ITM" if strike < spot_price else "OTM")
        else:
            moneyness = "ATM" if strike_distance <= 150 else ("ITM" if strike > spot_price else "OTM")

        entry = {
            "symbol": inst.symbol,
            "underlying": inst.underlying,
            "option_type": inst.option_type,
            "action": "BUY",  # strictly long-only
            "strike": strike,
            "spot_price": spot_price,
            "strike_distance": strike_distance,
            "moneyness": moneyness,
            "expiry": exp.isoformat() if exp else None,
            "dte_days": round(max(0.0, dte_days), 1),
            "lot_size": inst.lot_size,
            "ltp": ltp,
            "bid": bid,
            "ask": ask,
            "spread_pct": sp,
            "volume": vol,
            "one_lot_premium": round(ltp * inst.lot_size, 2),
        }
        if reasons:
            entry["rejection_reasons"] = reasons
            rejected.append(entry)
        else:
            selected.append(entry)

    # Rank nearest expiry first, then closest to ATM, then tightest spread.
    selected.sort(key=lambda r: (r["dte_days"], r["strike_distance"], r["spread_pct"]))
    return {
        "underlying": norm_under,
        "spot_price": spot_price,
        "direction": norm_dir,
        "option_type": target_type,
        "options_mode": "LONG_ONLY_PAPER",
        "selected": selected,
        "rejected": rejected,
    }
