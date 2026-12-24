from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.ai.regime import classify_market_regime
from app.config import settings
from app.market.indicators import compute_snapshot_indicators
from app.market.session import is_nse_market_open
from app.models import Candle, Instrument, Quote, Strategy
from app.strategies.engine import compute_stop_and_target, pick_best_strategy


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_market_context(db: Session, symbol: str, timeframe: str = "5m") -> dict | None:
    sym = symbol.strip().upper()
    inst = db.query(Instrument).filter(Instrument.symbol == sym).first()
    if not inst:
        return None

    candles_rows = (
        db.query(Candle)
        .filter(Candle.instrument_id == inst.id, Candle.timeframe == timeframe)
        .order_by(Candle.timestamp.desc())
        .limit(40)
        .all()
    )
    candles_rows.reverse()
    candles = [
        {
            "timestamp": _ensure_utc(c.timestamp).isoformat(),
            "open": c.open,
            "high": c.high,
            "low": c.low,
            "close": c.close,
            "volume": c.volume,
        }
        for c in candles_rows
    ]

    quote = (
        db.query(Quote)
        .filter(Quote.instrument_id == inst.id)
        .order_by(Quote.timestamp.desc())
        .first()
    )
    now = datetime.now(timezone.utc)
    quote_ts = _ensure_utc(quote.timestamp) if quote else None
    age_seconds = (now - quote_ts).total_seconds() if quote_ts else 999999.0
    data_is_fresh = age_seconds <= settings.stale_data_seconds

    bid = quote.bid if quote else (candles[-1]["close"] if candles else 0.0)
    ask = quote.ask if quote else (candles[-1]["close"] if candles else 0.0)
    ltp = quote.ltp if quote else (candles[-1]["close"] if candles else 0.0)
    volume = quote.volume if quote else 0

    indicators = compute_snapshot_indicators(candles, bid, ask)
    market_open, market_note = is_nse_market_open(now)

    allowed_strategies = [
        s.id
        for s in db.query(Strategy)
        .filter(Strategy.enabled.is_(True), Strategy.segment == inst.segment)
        .all()
    ]

    expiry_utc = _ensure_utc(inst.expiry)
    not_expired = (expiry_utc is None) or (expiry_utc > now)

    ctx = {
        "instrument_id": inst.id,
        "exchange": inst.exchange,
        "token": inst.token,
        "symbol": inst.symbol,
        "segment": inst.segment,
        "underlying": inst.underlying,
        "expiry": expiry_utc.isoformat() if expiry_utc else None,
        "strike": inst.strike,
        "option_type": inst.option_type,
        "lot_size": inst.lot_size,
        "tick_size": inst.tick_size,
        "trading_status": inst.trading_status,
        "is_allowlisted": inst.is_allowlisted,
        "not_expired": not_expired,
        "instrument_version": inst.version,
        "timeframe": timeframe,
        "timestamp": now.isoformat(),
        "quote": {
            "timestamp": quote_ts.isoformat() if quote_ts else None,
            "bid": bid,
            "ask": ask,
            "ltp": ltp,
            "volume": volume,
            "age_seconds": round(age_seconds, 1),
            "source": quote.source if quote else "SIMULATED_FEED",
        },
        "data_is_fresh": data_is_fresh,
        "market_is_open": market_open,
        "market_status_note": market_note,
        "indicators": indicators,
        "allowlisted_strategies": allowed_strategies,
        "candles": candles[-20:],
    }
    ctx["market_regime"] = classify_market_regime(ctx)
    return ctx


def suggest_stop_price(context: dict, action: str) -> float:
    """Deterministic Python stop distance calculation (AI never supplies stop price)."""
    stop, _ = compute_stop_and_target(
        ltp=float(context["quote"]["ltp"]),
        action=action,
        segment=context["segment"],
        tick_size=float(context["tick_size"]),
        atr14=context["indicators"].get("atr14"),
    )
    return stop


def suggest_target_price(context: dict, action: str) -> float:
    """Deterministic Python target calculation (2R default)."""
    _, target = compute_stop_and_target(
        ltp=float(context["quote"]["ltp"]),
        action=action,
        segment=context["segment"],
        tick_size=float(context["tick_size"]),
        atr14=context["indicators"].get("atr14"),
    )
    return target


def scan_candidates(db: Session, timeframe: str = "5m") -> list[dict]:
    """Evaluate all active instruments via the shared deterministic strategy engine."""
    instruments = (
        db.query(Instrument)
        .filter(Instrument.trading_status == "ACTIVE")
        .order_by(Instrument.segment, Instrument.symbol)
        .all()
    )
    results: list[dict] = []
    for inst in instruments:
        ctx = build_market_context(db, inst.symbol, timeframe=timeframe)
        if not ctx:
            continue
        ind = ctx["indicators"]
        ltp = float(ctx["quote"]["ltp"])
        sp = ind.get("spread_pct") or 0.0
        max_spread = 0.25 if inst.segment == "NSE_CASH" else 1.5
        liquid_ok = sp <= max_spread
        regime_info = ctx["market_regime"]

        if not inst.is_allowlisted:
            score = 0
            suggested_action = "NO_TRADE"
            suggested_strategy = ctx["allowlisted_strategies"][0] if ctx["allowlisted_strategies"] else "NONE"
            stop_p = suggest_stop_price(ctx, "BUY")
            target_p = suggest_target_price(ctx, "BUY")
            reasons = ["Not allowlisted"]
        elif not ctx["not_expired"]:
            score = 0
            suggested_action = "NO_TRADE"
            suggested_strategy = ctx["allowlisted_strategies"][0] if ctx["allowlisted_strategies"] else "NONE"
            stop_p = suggest_stop_price(ctx, "BUY")
            target_p = suggest_target_price(ctx, "BUY")
            reasons = ["Instrument expired"]
        elif not ctx["data_is_fresh"]:
            score = 0
            suggested_action = "NO_TRADE"
            suggested_strategy = ctx["allowlisted_strategies"][0] if ctx["allowlisted_strategies"] else "NONE"
            stop_p = suggest_stop_price(ctx, "BUY")
            target_p = suggest_target_price(ctx, "BUY")
            reasons = ["Stale market data"]
        elif not liquid_ok:
            score = 0
            suggested_action = "NO_TRADE"
            suggested_strategy = ctx["allowlisted_strategies"][0] if ctx["allowlisted_strategies"] else "NONE"
            stop_p = suggest_stop_price(ctx, "BUY")
            target_p = suggest_target_price(ctx, "BUY")
            reasons = [f"Wide spread ({sp:.2f}% > {max_spread:.2f}%)"]
        else:
            best = pick_best_strategy(ctx)
            score = best.score
            suggested_action = best.action
            suggested_strategy = best.strategy_id
            stop_p = best.stop_price or suggest_stop_price(ctx, suggested_action if suggested_action in ("BUY", "SELL") else "BUY")
            target_p = best.target_price or suggest_target_price(ctx, suggested_action if suggested_action in ("BUY", "SELL") else "BUY")
            reasons = best.reasons

        results.append({
            "symbol": inst.symbol,
            "segment": inst.segment,
            "underlying": inst.underlying,
            "expiry": ctx["expiry"],
            "strike": inst.strike,
            "option_type": inst.option_type,
            "lot_size": inst.lot_size,
            "is_allowlisted": inst.is_allowlisted,
            "ltp": ltp,
            "bid": ctx["quote"]["bid"],
            "ask": ctx["quote"]["ask"],
            "spread_pct": sp,
            "vwap": ind.get("vwap"),
            "ema9": ind.get("ema9"),
            "ema21": ind.get("ema21"),
            "rsi14": ind.get("rsi14"),
            "atr14": ind.get("atr14"),
            "volume_ratio": ind.get("volume_ratio") or 0.0,
            "regime": regime_info["regime"],
            "data_is_fresh": ctx["data_is_fresh"],
            "liquid_ok": liquid_ok,
            "score": min(100, score),
            "suggested_action": suggested_action,
            "suggested_strategy": suggested_strategy,
            "suggested_stop_price": stop_p,
            "suggested_target_price": target_p,
            "reasons": reasons,
            "source": ctx["quote"]["source"],
        })

    results.sort(key=lambda r: (r["is_allowlisted"], r["suggested_action"] != "NO_TRADE", r["score"]), reverse=True)
    return results
