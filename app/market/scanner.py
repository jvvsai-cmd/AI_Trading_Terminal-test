from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.config import settings
from app.market.indicators import compute_snapshot_indicators, round_to_tick
from app.market.session import is_nse_market_open
from app.models import Candle, Instrument, Quote, Strategy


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

    return {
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


def suggest_stop_price(context: dict, action: str) -> float:
    """Deterministic Python stop distance calculation (AI never supplies stop price)."""
    ltp = float(context["quote"]["ltp"])
    tick = float(context["tick_size"])
    seg = context["segment"]
    atr = context["indicators"].get("atr14")

    if seg == "NSE_INDEX_OPTION":
        # Long-option risk stop: 20% below premium, rounded to tick.
        stop = ltp * 0.80
        return max(tick, round_to_tick(stop, tick))

    distance = (float(atr) * 1.5) if atr and atr > 0 else ltp * 0.015
    if action == "SELL":
        return round_to_tick(ltp + distance, tick)
    return max(tick, round_to_tick(ltp - distance, tick))


def scan_candidates(db: Session, timeframe: str = "5m") -> list[dict]:
    """Evaluate all allowlisted active instruments for 5m deterministic candidate setups."""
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
        vwap_val = ind.get("vwap")
        ema9 = ind.get("ema9")
        ema21 = ind.get("ema21")
        rsi14 = ind.get("rsi14")
        vol_ratio = ind.get("volume_ratio") or 0.0
        sp = ind.get("spread_pct") or 0.0

        max_spread = 0.25 if inst.segment == "NSE_CASH" else 1.5
        liquid_ok = sp <= max_spread

        score = 0
        suggested_action = "NO_TRADE"
        suggested_strategy = ctx["allowlisted_strategies"][0] if ctx["allowlisted_strategies"] else "NONE"
        reasons: list[str] = []

        if not inst.is_allowlisted:
            reasons.append("Not allowlisted")
        elif not ctx["not_expired"]:
            reasons.append("Instrument expired")
        elif not ctx["data_is_fresh"]:
            reasons.append("Stale market data")
        elif not liquid_ok:
            reasons.append(f"Wide spread ({sp:.2f}% > {max_spread:.2f}%)")
        else:
            if inst.segment == "NSE_CASH":
                if vwap_val and ltp > vwap_val:
                    score += 30
                    reasons.append("Above VWAP")
                elif vwap_val and ltp < vwap_val:
                    score += 20
                    reasons.append("Below VWAP")
                if ema9 and ema21 and ema9 > ema21:
                    score += 25
                    reasons.append("EMA9 > EMA21")
                elif ema9 and ema21 and ema9 < ema21:
                    score += 20
                    reasons.append("EMA9 < EMA21")
                if vol_ratio >= 1.1:
                    score += 20
                    reasons.append(f"Vol ratio {vol_ratio:.2f}x")
                if ltp > ind["orb_high"]:
                    score += 25
                    suggested_strategy = "ORB_MOMENTUM"
                    reasons.append("Above ORB high")
                elif vwap_val and ltp > vwap_val and ema9 and ema21 and ema9 > ema21:
                    suggested_strategy = "VWAP_BREAKOUT"
                elif ema9 and ema21 and ema9 > ema21:
                    suggested_strategy = "EMA_PULLBACK"

                if vwap_val and ltp > vwap_val and ema9 and ema21 and ema9 > ema21:
                    suggested_action = "BUY"
                elif vwap_val and ltp < vwap_val and ema9 and ema21 and ema9 < ema21 and (rsi14 is None or rsi14 < 48):
                    suggested_action = "SELL"
            else:
                # NSE index options: LONG ONLY (BUY CE or BUY PE). Never propose short options.
                if vwap_val and ltp > vwap_val:
                    score += 40
                    reasons.append("Premium > VWAP")
                if ema9 and ema21 and ema9 > ema21:
                    score += 35
                    reasons.append("Option EMA9 > EMA21")
                if vol_ratio >= 1.1:
                    score += 25
                    reasons.append(f"Vol ratio {vol_ratio:.2f}x")
                suggested_strategy = "LONG_OPTION_MOMENTUM"
                if vwap_val and ltp > vwap_val and ema9 and ema21 and ema9 > ema21:
                    suggested_action = "BUY"
                else:
                    reasons.append("Long-only filter: waiting for bullish premium momentum")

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
            "vwap": vwap_val,
            "ema9": ema9,
            "ema21": ema21,
            "rsi14": rsi14,
            "atr14": ind.get("atr14"),
            "volume_ratio": vol_ratio,
            "data_is_fresh": ctx["data_is_fresh"],
            "liquid_ok": liquid_ok,
            "score": min(100, score),
            "suggested_action": suggested_action,
            "suggested_strategy": suggested_strategy,
            "suggested_stop_price": suggest_stop_price(ctx, suggested_action if suggested_action in ("BUY", "SELL") else "BUY"),
            "reasons": reasons,
            "source": ctx["quote"]["source"],
        })

    results.sort(key=lambda r: (r["is_allowlisted"], r["suggested_action"] != "NO_TRADE", r["score"]), reverse=True)
    return results
