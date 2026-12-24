from enum import Enum
from typing import Any


class MarketRegime(str, Enum):
    TRENDING_UP = "TRENDING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    RANGING = "RANGING"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    LOW_LIQUIDITY = "LOW_LIQUIDITY"


def classify_market_regime(context: dict[str, Any]) -> dict[str, Any]:
    """Deterministic 5m market regime classification injected into AI context and audit logs."""
    ind = context.get("indicators") or {}
    quote = context.get("quote") or {}
    segment = context.get("segment", "NSE_CASH")
    ltp = float(quote.get("ltp") or ind.get("last_close") or 0.0)
    vwap = ind.get("vwap")
    ema9 = ind.get("ema9")
    ema21 = ind.get("ema21")
    atr14 = ind.get("atr14")
    spread_pct = float(ind.get("spread_pct") or 0.0)

    max_spread = 0.25 if segment == "NSE_CASH" else 1.5
    atr_pct = round((float(atr14) / ltp) * 100.0, 3) if (atr14 and ltp > 0) else 0.0
    high_vol_threshold = 0.65 if segment == "NSE_CASH" else 4.0

    trend_strength = 0.0
    if ema9 and ema21 and ltp > 0:
        trend_strength = round(((float(ema9) - float(ema21)) / ltp) * 100.0, 3)

    reasons: list[str] = []
    if spread_pct > max_spread:
        regime = MarketRegime.LOW_LIQUIDITY
        reasons.append(f"Spread {spread_pct:.2f}% exceeds limit {max_spread:.2f}%.")
    elif atr_pct >= high_vol_threshold:
        regime = MarketRegime.HIGH_VOLATILITY
        reasons.append(f"ATR {atr_pct:.2f}% exceeds volatility threshold {high_vol_threshold:.2f}%.")
    elif ema9 and ema21 and ema9 > ema21 and vwap and ltp > vwap and trend_strength >= 0.05:
        regime = MarketRegime.TRENDING_UP
        reasons.append(f"Price > VWAP ({vwap}) and EMA9 > EMA21 (spread {trend_strength:.3f}%).")
    elif ema9 and ema21 and ema9 < ema21 and vwap and ltp < vwap and trend_strength <= -0.05:
        regime = MarketRegime.TRENDING_DOWN
        reasons.append(f"Price < VWAP ({vwap}) and EMA9 < EMA21 (spread {trend_strength:.3f}%).")
    else:
        regime = MarketRegime.RANGING
        reasons.append("No decisive EMA/VWAP trend separation.")

    return {
        "regime": regime.value,
        "atr_pct": atr_pct,
        "spread_pct": spread_pct,
        "trend_strength_pct": trend_strength,
        "reasons": reasons,
    }
