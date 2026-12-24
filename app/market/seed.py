import random
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from app.config import settings
from app.market.indicators import round_to_tick
from app.market.session import current_ist_trade_date
from app.models import Candle, Instrument, Quote, RiskState, Strategy, SystemEvent


def _next_weekly_thursday(now_utc: datetime) -> datetime:
    days_ahead = (3 - now_utc.weekday()) % 7
    if days_ahead <= 1:
        days_ahead += 7
    target = now_utc + timedelta(days=days_ahead)
    return target.replace(hour=10, minute=0, second=0, microsecond=0)


DEFAULT_STRATEGIES = [
    {
        "id": "VWAP_BREAKOUT",
        "name": "VWAP Breakout (Cash)",
        "version": "1.0.0",
        "segment": "NSE_CASH",
        "description": "5m momentum breakout above/below session VWAP with volume confirmation.",
        "parameters_json": {"min_vol_ratio": 1.15, "atr_stop_mult": 1.5},
        "enabled": True,
    },
    {
        "id": "EMA_PULLBACK",
        "name": "EMA 9/21 Pullback (Cash)",
        "version": "1.0.0",
        "segment": "NSE_CASH",
        "description": "Trend continuation when price aligns with EMA9/EMA21 and moderate RSI.",
        "parameters_json": {"rsi_low": 42, "rsi_high": 72, "atr_stop_mult": 1.4},
        "enabled": True,
    },
    {
        "id": "ORB_MOMENTUM",
        "name": "Opening Range Breakout (Cash)",
        "version": "1.0.0",
        "segment": "NSE_CASH",
        "description": "Break of the first 15m (3x5m) range with liquidity guardrails.",
        "parameters_json": {"max_spread_pct": 0.25, "atr_stop_mult": 1.5},
        "enabled": True,
    },
    {
        "id": "LONG_OPTION_MOMENTUM",
        "name": "Long Index Option Momentum",
        "version": "1.0.0",
        "segment": "NSE_INDEX_OPTION",
        "description": "Paper-only LONG CE/PE breakout. Short options strictly prohibited.",
        "parameters_json": {"long_only": True, "max_spread_pct": 1.5, "stop_pct": 0.20},
        "enabled": True,
    },
]

CASH_SEED = [
    ("2885", "RELIANCE", 2945.0, 1, 0.05, True, 0.0022, 0.0018),
    ("11536", "TCS", 4120.0, 1, 0.05, True, 0.0018, 0.0012),
    ("1333", "HDFCBANK", 1685.0, 1, 0.05, True, 0.0019, -0.0009),
    ("1594", "INFY", 1890.0, 1, 0.05, True, 0.0020, 0.0015),
    ("4963", "ICICIBANK", 1245.0, 1, 0.05, True, 0.0019, 0.0011),
    ("3045", "SBIN", 825.0, 1, 0.05, True, 0.0024, 0.0014),
    ("10604", "BHARTIARTL", 1640.0, 1, 0.05, True, 0.0020, 0.0008),
    ("11483", "LT", 3610.0, 1, 0.05, False, 0.0018, 0.0004),  # non-allowlisted example
]


def _generate_candles(
    rng: random.Random,
    instrument: Instrument,
    base_price: float,
    volatility: float,
    drift: float,
    now_utc: datetime,
    bars: int = 36,
) -> list[Candle]:
    start = now_utc.replace(second=0, microsecond=0) - timedelta(minutes=5 * bars)
    price = base_price * (1.0 - drift * bars * 0.35)
    candles: list[Candle] = []
    for i in range(bars):
        ts = start + timedelta(minutes=5 * (i + 1))
        # Add stronger tail momentum on the final few bars to create visible scanner setups.
        tail_boost = drift * 2.2 if i >= bars - 5 else drift * 0.5
        step = rng.gauss(tail_boost, volatility)
        open_p = round_to_tick(price, instrument.tick_size)
        close_p = max(instrument.tick_size * 10, round_to_tick(open_p * (1.0 + step), instrument.tick_size))
        wick_up = abs(rng.gauss(0, volatility * 0.55))
        wick_dn = abs(rng.gauss(0, volatility * 0.55))
        high_p = round_to_tick(max(open_p, close_p) * (1.0 + wick_up), instrument.tick_size)
        low_p = max(
            instrument.tick_size * 5,
            round_to_tick(min(open_p, close_p) * (1.0 - wick_dn), instrument.tick_size),
        )
        base_vol = 28000 if instrument.segment == "NSE_CASH" else 95000
        vol_mult = 1.65 if i >= bars - 2 else rng.uniform(0.7, 1.35)
        volume = int(base_vol * vol_mult)
        candles.append(
            Candle(
                instrument_id=instrument.id,
                timeframe="5m",
                timestamp=ts,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=volume,
                source="SIMULATED_FEED",
            )
        )
        price = close_p
    return candles


def seed_database(db: Session) -> None:
    """Idempotently populate strategies, instrument master, 5m candles, quotes, and risk_state."""
    now = datetime.now(timezone.utc)
    today = current_ist_trade_date(now)

    # 1. Versioned allowlisted strategies
    for item in DEFAULT_STRATEGIES:
        if not db.get(Strategy, item["id"]):
            db.add(Strategy(**item, updated_at=now))

    # 2. Daily risk state
    risk_state = db.query(RiskState).filter(RiskState.trade_date == today).first()
    if not risk_state:
        db.add(
            RiskState(
                trade_date=today,
                available_capital=settings.default_paper_capital,
                realized_pnl=0.0,
                unrealized_pnl=0.0,
                exposure=0.0,
                open_positions=0,
                kill_switch=False,
                updated_at=now,
            )
        )

    # 3. Instruments + candles + quotes (only seed when empty)
    if db.query(Instrument).count() == 0:
        rng = random.Random(42)
        expiry = _next_weekly_thursday(now)
        expiry_tag = expiry.strftime("%d%b").upper()

        for token, sym, base_p, lot, tick, allowlisted, vol, drift in CASH_SEED:
            inst = Instrument(
                exchange="NSE",
                token=token,
                symbol=sym,
                segment="NSE_CASH",
                underlying=sym,
                lot_size=lot,
                tick_size=tick,
                trading_status="ACTIVE",
                is_allowlisted=allowlisted,
                version=1,
                updated_at=now,
            )
            db.add(inst)
            db.flush()
            candles = _generate_candles(rng, inst, base_p, vol, drift, now)
            db.add_all(candles)
            last = candles[-1]
            half_spread = round_to_tick(max(tick, last.close * 0.0003), tick)
            db.add(
                Quote(
                    instrument_id=inst.id,
                    timestamp=now,
                    bid=round_to_tick(last.close - half_spread, tick),
                    ask=round_to_tick(last.close + half_spread, tick),
                    ltp=last.close,
                    volume=last.volume,
                    source="SIMULATED_FEED",
                )
            )

        option_seed = [
            ("52101", f"NIFTY{expiry_tag}24500CE", "NIFTY", 24500.0, "CE", 75, 168.5, 0.014, 0.008),
            ("52102", f"NIFTY{expiry_tag}24500PE", "NIFTY", 24500.0, "PE", 75, 142.0, 0.014, -0.004),
            ("52201", f"BANKNIFTY{expiry_tag}52000CE", "BANKNIFTY", 52000.0, "CE", 30, 315.0, 0.016, 0.007),
            ("52202", f"BANKNIFTY{expiry_tag}52000PE", "BANKNIFTY", 52000.0, "PE", 30, 285.0, 0.016, -0.003),
        ]
        for token, sym, underlying, strike, opt_type, lot, base_p, vol, drift in option_seed:
            inst = Instrument(
                exchange="NFO",
                token=token,
                symbol=sym,
                segment="NSE_INDEX_OPTION",
                underlying=underlying,
                expiry=expiry,
                strike=strike,
                option_type=opt_type,
                lot_size=lot,
                tick_size=0.05,
                trading_status="ACTIVE",
                is_allowlisted=True,
                version=1,
                updated_at=now,
            )
            db.add(inst)
            db.flush()
            candles = _generate_candles(rng, inst, base_p, vol, drift, now)
            db.add_all(candles)
            last = candles[-1]
            half_spread = round_to_tick(max(0.10, last.close * 0.003), 0.05)
            db.add(
                Quote(
                    instrument_id=inst.id,
                    timestamp=now,
                    bid=max(0.05, round_to_tick(last.close - half_spread, 0.05)),
                    ask=round_to_tick(last.close + half_spread, 0.05),
                    ltp=last.close,
                    volume=last.volume,
                    source="SIMULATED_FEED",
                )
            )

        db.add(
            SystemEvent(
                severity="INFO",
                component="seed",
                event_type="BOOTSTRAP",
                message="Seeded versioned NSE cash & long index-option instrument master (SIMULATED_FEED, PAPER_ONLY).",
                metadata_json={"cash_count": len(CASH_SEED), "option_count": len(option_seed)},
            )
        )

    db.commit()
