from typing import Sequence


def round_to_tick(price: float, tick_size: float = 0.05) -> float:
    if tick_size <= 0:
        return round(price, 2)
    return round(round(price / tick_size) * tick_size, 2)


def ema(values: Sequence[float], period: int) -> float | None:
    if len(values) < period or period <= 0:
        return None
    k = 2.0 / (period + 1)
    result = sum(values[:period]) / period
    for val in values[period:]:
        result = val * k + result * (1.0 - k)
    return round(result, 4)


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses += abs(delta)
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def vwap(candles: Sequence[dict]) -> float | None:
    total_vol = 0.0
    total_pv = 0.0
    for c in candles:
        vol = float(c["volume"])
        if vol <= 0:
            continue
        typical = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        total_pv += typical * vol
        total_vol += vol
    if total_vol <= 0:
        return None
    return round(total_pv / total_vol, 2)


def atr(candles: Sequence[dict], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i - 1]["close"])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    avg_tr = sum(trs[:period]) / period
    for tr in trs[period:]:
        avg_tr = (avg_tr * (period - 1) + tr) / period
    return round(avg_tr, 2)


def volume_ratio(candles: Sequence[dict], lookback: int = 10) -> float | None:
    if len(candles) < 2:
        return None
    recent = float(candles[-1]["volume"])
    window = candles[-(lookback + 1):-1] if len(candles) > lookback else candles[:-1]
    avg_vol = sum(float(c["volume"]) for c in window) / max(len(window), 1)
    if avg_vol <= 0:
        return None
    return round(recent / avg_vol, 2)


def spread_pct(bid: float, ask: float) -> float:
    mid = (bid + ask) / 2.0
    if mid <= 0:
        return 0.0
    return round(((ask - bid) / mid) * 100.0, 4)


def compute_snapshot_indicators(candles: Sequence[dict], bid: float, ask: float) -> dict:
    closes = [float(c["close"]) for c in candles]
    last_close = closes[-1] if closes else 0.0
    vwap_val = vwap(candles)
    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)
    rsi14 = rsi(closes, 14)
    atr14 = atr(candles, 14)
    vol_ratio = volume_ratio(candles, 10)
    sp = spread_pct(bid, ask)

    opening_range = candles[:3] if len(candles) >= 3 else candles
    orb_high = max(float(c["high"]) for c in opening_range) if opening_range else last_close
    orb_low = min(float(c["low"]) for c in opening_range) if opening_range else last_close

    return {
        "last_close": round(last_close, 2),
        "vwap": vwap_val,
        "ema9": ema9,
        "ema21": ema21,
        "rsi14": rsi14,
        "atr14": atr14,
        "volume_ratio": vol_ratio,
        "spread_pct": sp,
        "orb_high": round(orb_high, 2),
        "orb_low": round(orb_low, 2),
        "above_vwap": bool(vwap_val is not None and last_close > vwap_val),
        "ema_bullish": bool(ema9 is not None and ema21 is not None and ema9 > ema21),
    }
