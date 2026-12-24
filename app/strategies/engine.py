from dataclasses import dataclass, field
from typing import Any
from app.market.indicators import round_to_tick


@dataclass
class StrategyResult:
    strategy_id: str
    action: str  # BUY | SELL | NO_TRADE
    score: int
    confidence: float
    stop_price: float | None = None
    target_price: float | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "action": self.action,
            "score": self.score,
            "confidence": self.confidence,
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "reasons": self.reasons,
        }


def compute_stop_and_target(
    ltp: float,
    action: str,
    segment: str,
    tick_size: float = 0.05,
    atr14: float | None = None,
    reward_risk: float = 2.0,
) -> tuple[float, float]:
    """Deterministic Python stop-loss and target calculation (AI never sets these)."""
    if segment == "NSE_INDEX_OPTION":
        # Long-option risk stop: 20% below premium; target: 2R (+40%).
        stop = max(tick_size, round_to_tick(ltp * 0.80, tick_size))
        risk = max(tick_size, ltp - stop)
        target = round_to_tick(ltp + risk * reward_risk, tick_size)
        return stop, target

    distance = (float(atr14) * 1.5) if atr14 and atr14 > 0 else ltp * 0.015
    distance = max(tick_size * 2, distance)
    if action == "SELL":
        stop = round_to_tick(ltp + distance, tick_size)
        target = max(tick_size, round_to_tick(ltp - distance * reward_risk, tick_size))
        return stop, target

    stop = max(tick_size, round_to_tick(ltp - distance, tick_size))
    target = round_to_tick(ltp + distance * reward_risk, tick_size)
    return stop, target


def evaluate_vwap_breakout(context: dict[str, Any]) -> StrategyResult:
    ind = context["indicators"]
    ltp = float(context["quote"]["ltp"])
    vwap = ind.get("vwap")
    ema9 = ind.get("ema9")
    ema21 = ind.get("ema21")
    rsi14 = ind.get("rsi14")
    vol_ratio = ind.get("volume_ratio") or 1.0
    reasons: list[str] = []
    score = 0

    if context["segment"] != "NSE_CASH":
        return StrategyResult("VWAP_BREAKOUT", "NO_TRADE", 0, 0.0, reasons=["Cash-only strategy."])

    if vwap and ltp > vwap:
        score += 30
        reasons.append("Above VWAP")
    elif vwap and ltp < vwap:
        score += 20
        reasons.append("Below VWAP")

    if ema9 and ema21 and ema9 > ema21:
        score += 25
        reasons.append("EMA9 > EMA21")
    elif ema9 and ema21 and ema9 < ema21:
        score += 20
        reasons.append("EMA9 < EMA21")

    if vol_ratio >= 1.15:
        score += 25
        reasons.append(f"Vol ratio {vol_ratio:.2f}x")

    action = "NO_TRADE"
    confidence = 0.35
    if vwap and ltp > vwap and ema9 and ema21 and ema9 > ema21:
        action = "BUY"
        confidence = min(0.82, round(0.55 + (vol_ratio - 1.0) * 0.12, 2))
    elif vwap and ltp < vwap and ema9 and ema21 and ema9 < ema21 and (rsi14 is None or rsi14 < 48):
        action = "SELL"
        confidence = 0.60
        reasons.append(f"RSI {rsi14} < 48")

    stop, target = compute_stop_and_target(
        ltp, action if action != "NO_TRADE" else "BUY", context["segment"], context["tick_size"], ind.get("atr14")
    )
    return StrategyResult("VWAP_BREAKOUT", action, min(100, score), confidence, stop, target, reasons)


def evaluate_ema_pullback(context: dict[str, Any]) -> StrategyResult:
    ind = context["indicators"]
    ltp = float(context["quote"]["ltp"])
    ema9 = ind.get("ema9")
    ema21 = ind.get("ema21")
    rsi14 = ind.get("rsi14")
    reasons: list[str] = []
    score = 0

    if context["segment"] != "NSE_CASH":
        return StrategyResult("EMA_PULLBACK", "NO_TRADE", 0, 0.0, reasons=["Cash-only strategy."])

    action = "NO_TRADE"
    confidence = 0.30
    if ema9 and ema21:
        near_ema9 = abs(ltp - ema9) / max(ltp, 1.0) <= 0.008
        if ema9 > ema21 and (rsi14 is None or 42 <= rsi14 <= 72):
            score += 45
            reasons.append("Bullish EMA9 > EMA21 trend")
            if near_ema9 and ltp >= ema21:
                score += 35
                action = "BUY"
                confidence = 0.62
                reasons.append("Pullback near EMA9 holding above EMA21")
        elif ema9 < ema21 and (rsi14 is None or 28 <= rsi14 <= 58):
            score += 40
            reasons.append("Bearish EMA9 < EMA21 trend")
            if near_ema9 and ltp <= ema21:
                score += 30
                action = "SELL"
                confidence = 0.58
                reasons.append("Pullback near EMA9 holding below EMA21")

    stop, target = compute_stop_and_target(
        ltp, action if action != "NO_TRADE" else "BUY", context["segment"], context["tick_size"], ind.get("atr14")
    )
    return StrategyResult("EMA_PULLBACK", action, min(100, score), confidence, stop, target, reasons)


def evaluate_orb_momentum(context: dict[str, Any]) -> StrategyResult:
    ind = context["indicators"]
    ltp = float(context["quote"]["ltp"])
    vwap = ind.get("vwap")
    orb_high = ind.get("orb_high")
    orb_low = ind.get("orb_low")
    vol_ratio = ind.get("volume_ratio") or 1.0
    spread = ind.get("spread_pct") or 0.0
    reasons: list[str] = []
    score = 0

    if context["segment"] != "NSE_CASH":
        return StrategyResult("ORB_MOMENTUM", "NO_TRADE", 0, 0.0, reasons=["Cash-only strategy."])
    if spread > 0.25:
        return StrategyResult("ORB_MOMENTUM", "NO_TRADE", 0, 0.0, reasons=[f"Wide spread {spread:.2f}%"])

    action = "NO_TRADE"
    confidence = 0.30
    if orb_high and ltp > orb_high:
        score += 55
        reasons.append(f"Above ORB high ({orb_high})")
        if vwap and ltp > vwap:
            score += 25
            reasons.append("Confirmed above VWAP")
            action = "BUY"
            confidence = min(0.85, round(0.58 + (vol_ratio - 1.0) * 0.15, 2))
        if vol_ratio >= 1.1:
            score += 20
            reasons.append(f"Vol ratio {vol_ratio:.2f}x")
    elif orb_low and ltp < orb_low:
        score += 50
        reasons.append(f"Below ORB low ({orb_low})")
        if vwap and ltp < vwap:
            score += 25
            reasons.append("Confirmed below VWAP")
            action = "SELL"
            confidence = 0.62

    stop, target = compute_stop_and_target(
        ltp, action if action != "NO_TRADE" else "BUY", context["segment"], context["tick_size"], ind.get("atr14")
    )
    return StrategyResult("ORB_MOMENTUM", action, min(100, score), confidence, stop, target, reasons)


def evaluate_long_option_momentum(context: dict[str, Any]) -> StrategyResult:
    """Strictly LONG ONLY index option strategy. Never emits SELL."""
    ind = context["indicators"]
    ltp = float(context["quote"]["ltp"])
    vwap = ind.get("vwap")
    ema9 = ind.get("ema9")
    ema21 = ind.get("ema21")
    vol_ratio = ind.get("volume_ratio") or 1.0
    reasons: list[str] = []
    score = 0

    if context["segment"] != "NSE_INDEX_OPTION":
        return StrategyResult("LONG_OPTION_MOMENTUM", "NO_TRADE", 0, 0.0, reasons=["Index-option strategy only."])

    if vwap and ltp > vwap:
        score += 40
        reasons.append("Premium > VWAP")
    if ema9 and ema21 and ema9 > ema21:
        score += 35
        reasons.append("Option EMA9 > EMA21")
    if vol_ratio >= 1.1:
        score += 25
        reasons.append(f"Vol ratio {vol_ratio:.2f}x")

    action = "NO_TRADE"
    confidence = 0.35
    if vwap and ltp > vwap and ema9 and ema21 and ema9 > ema21:
        action = "BUY"
        confidence = min(0.78, round(0.58 + (vol_ratio - 1.0) * 0.10, 2))
    else:
        reasons.append("Long-only filter: waiting for bullish premium momentum")

    stop, target = compute_stop_and_target(
        ltp, "BUY", context["segment"], context["tick_size"], ind.get("atr14")
    )
    return StrategyResult("LONG_OPTION_MOMENTUM", action, min(100, score), confidence, stop, target, reasons)


STRATEGY_REGISTRY = {
    "VWAP_BREAKOUT": evaluate_vwap_breakout,
    "EMA_PULLBACK": evaluate_ema_pullback,
    "ORB_MOMENTUM": evaluate_orb_momentum,
    "LONG_OPTION_MOMENTUM": evaluate_long_option_momentum,
}


def evaluate_all_strategies(context: dict[str, Any]) -> list[StrategyResult]:
    allowed = set(context.get("allowlisted_strategies") or [])
    results: list[StrategyResult] = []
    for strat_id, fn in STRATEGY_REGISTRY.items():
        if allowed and strat_id not in allowed:
            continue
        results.append(fn(context))
    results.sort(key=lambda r: (r.action != "NO_TRADE", r.score), reverse=True)
    return results


def pick_best_strategy(context: dict[str, Any]) -> StrategyResult:
    results = evaluate_all_strategies(context)
    if results:
        return results[0]
    ltp = float(context["quote"]["ltp"])
    stop, target = compute_stop_and_target(ltp, "BUY", context["segment"], context["tick_size"])
    return StrategyResult("NONE", "NO_TRADE", 0, 0.0, stop, target, ["No allowlisted strategy available."])
