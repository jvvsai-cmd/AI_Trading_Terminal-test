from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.ai.provider import HttpAIProvider, OPENAI_PROPOSAL_JSON_SCHEMA
from app.ai.regime import MarketRegime, classify_market_regime
from app.db import Base
from app.execution.paper import create_paper_order, evaluate_open_exits
from app.execution.state_machine import OrderStatus, OrderTransitionError, transition_order
from app.market.option_selector import select_option_contracts
from app.market.scanner import build_market_context
from app.market.seed import seed_database
from app.models import Instrument, PaperOrder, Position, RiskState, Trade
from app.risk import get_or_create_risk_state, validate_signal
from app.schemas import FORBIDDEN_AI_FIELDS, ProposedSignal, RiskRequest, Segment, SignalAction
from app.strategies.engine import evaluate_all_strategies, evaluate_long_option_momentum


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    seed_database(db)
    yield db
    db.close()


def test_order_state_machine_transitions(db_session):
    order = PaperOrder(
        client_order_id="SM-001",
        symbol="RELIANCE",
        segment="NSE_CASH",
        side="BUY",
        quantity=10,
        reference_price=2900.0,
        fill_price=2900.0,
        status=OrderStatus.PENDING.value,
    )
    db_session.add(order)
    db_session.flush()

    transition_order(db_session, order, OrderStatus.OPEN)
    assert order.status == "OPEN"
    transition_order(db_session, order, OrderStatus.PARTIAL)
    assert order.status == "PARTIAL"
    transition_order(db_session, order, OrderStatus.FILLED)
    assert order.status == "FILLED"

    # Terminal FILLED state cannot move back to OPEN or CANCELLED
    with pytest.raises(OrderTransitionError):
        transition_order(db_session, order, OrderStatus.OPEN)
    with pytest.raises(OrderTransitionError):
        transition_order(db_session, order, OrderStatus.CANCELLED)


def test_auto_stop_loss_and_target_exits(db_session):
    sig = ProposedSignal(
        symbol="RELIANCE",
        segment=Segment.CASH,
        action=SignalAction.BUY,
        strategy="VWAP_BREAKOUT",
        rationale="sl test",
        source_timestamp=datetime.now(timezone.utc),
    )
    req = RiskRequest(
        signal=sig,
        reference_price=100.0,
        stop_price=95.0,
        available_capital=300000.0,
        is_allowlisted=True,
        data_is_fresh=True,
        market_is_open=True,
    )
    risk = validate_signal(req)
    order = create_paper_order(db_session, sig, risk, 100.0, client_order_id="SL-TEST-1")
    assert order.status == OrderStatus.FILLED.value

    pos = db_session.query(Position).filter(Position.symbol == "RELIANCE").first()
    pos.last_price = 94.0  # breach stop-loss
    db_session.commit()

    res = evaluate_open_exits(db_session)
    assert res["exits_triggered"] == 1
    assert res["closed_trades"][0]["exit_reason"] == "STOP_LOSS_HIT"
    assert db_session.query(Trade).count() == 1

    # Target exit test
    order2 = create_paper_order(db_session, sig, risk, 100.0, client_order_id="TGT-TEST-1", target_price=110.0)
    assert order2.target_price == 110.0
    pos = db_session.query(Position).filter(Position.symbol == "RELIANCE").first()
    pos.last_price = 112.0  # breach target
    db_session.commit()

    res2 = evaluate_open_exits(db_session)
    assert res2["exits_triggered"] == 1
    assert res2["closed_trades"][0]["exit_reason"] == "TARGET_HIT"


def test_auto_eod_square_off_and_kill_switch(db_session):
    sig = ProposedSignal(
        symbol="INFY",
        segment=Segment.CASH,
        action=SignalAction.BUY,
        strategy="VWAP_BREAKOUT",
        rationale="eod test",
        source_timestamp=datetime.now(timezone.utc),
    )
    req = RiskRequest(
        signal=sig,
        reference_price=1500.0,
        stop_price=1470.0,
        available_capital=300000.0,
        is_allowlisted=True,
        data_is_fresh=True,
        market_is_open=True,
    )
    create_paper_order(db_session, sig, validate_signal(req), 1500.0, client_order_id="EOD-1")

    res = evaluate_open_exits(db_session, force_eod_cutoff=True)
    assert res["exits_triggered"] == 1
    assert res["closed_trades"][0]["exit_reason"] == "EOD_AUTO_SQUARE_OFF"

    # Simulate breaching -0.75% daily loss floor (-2250 on 300k)
    state = get_or_create_risk_state(db_session)
    state.realized_pnl = -2500.0
    db_session.commit()
    ks_res = evaluate_open_exits(db_session)
    assert ks_res["kill_switch_auto_triggered"] is True
    assert db_session.get(RiskState, state.id).kill_switch is True


def test_strategy_engine_and_long_only_option_strategy(db_session):
    ctx_cash = build_market_context(db_session, "RELIANCE")
    results = evaluate_all_strategies(ctx_cash)
    ids = {r.strategy_id for r in results}
    assert {"VWAP_BREAKOUT", "EMA_PULLBACK", "ORB_MOMENTUM"}.issubset(ids)

    opt = db_session.query(Instrument).filter(Instrument.segment == "NSE_INDEX_OPTION").first()
    ctx_opt = build_market_context(db_session, opt.symbol)
    # Force bearish option indicators to verify SELL is never emitted
    ctx_opt["indicators"]["vwap"] = 9999.0
    ctx_opt["indicators"]["ema9"] = 10.0
    ctx_opt["indicators"]["ema21"] = 50.0
    opt_res = evaluate_long_option_momentum(ctx_opt)
    assert opt_res.action == "NO_TRADE"


def test_option_contract_selector(db_session):
    bull = select_option_contracts(db_session, underlying="NIFTY", spot_price=24510.0, direction="BULLISH")
    assert bull["option_type"] == "CE"
    assert len(bull["selected"]) >= 1
    assert all(c["action"] == "BUY" for c in bull["selected"])

    bear = select_option_contracts(db_session, underlying="NIFTY", spot_price=24510.0, direction="BEARISH")
    assert bear["option_type"] == "PE"
    assert len(bear["selected"]) >= 1

    # Tight spread rejects illiquid contracts
    tight = select_option_contracts(
        db_session, underlying="NIFTY", spot_price=24510.0, direction="BULLISH", max_spread_pct=0.01
    )
    assert len(tight["selected"]) == 0
    assert len(tight["rejected"]) >= 1


def test_market_regime_classifier():
    base = {"segment": "NSE_CASH", "quote": {"ltp": 100.0}, "indicators": {"vwap": 99.0, "ema9": 100.2, "ema21": 99.8, "atr14": 0.3, "spread_pct": 0.05}}
    assert classify_market_regime(base)["regime"] == MarketRegime.TRENDING_UP.value

    down = {"segment": "NSE_CASH", "quote": {"ltp": 98.0}, "indicators": {"vwap": 99.5, "ema9": 98.2, "ema21": 99.0, "atr14": 0.3, "spread_pct": 0.05}}
    assert classify_market_regime(down)["regime"] == MarketRegime.TRENDING_DOWN.value

    low_liq = {"segment": "NSE_CASH", "quote": {"ltp": 100.0}, "indicators": {"spread_pct": 0.8, "atr14": 0.2}}
    assert classify_market_regime(low_liq)["regime"] == MarketRegime.LOW_LIQUIDITY.value

    high_vol = {"segment": "NSE_CASH", "quote": {"ltp": 100.0}, "indicators": {"spread_pct": 0.05, "atr14": 1.5}}
    assert classify_market_regime(high_vol)["regime"] == MarketRegime.HIGH_VOLATILITY.value

    ranging = {"segment": "NSE_CASH", "quote": {"ltp": 100.0}, "indicators": {"vwap": 100.0, "ema9": 100.01, "ema21": 100.0, "atr14": 0.2, "spread_pct": 0.05}}
    assert classify_market_regime(ranging)["regime"] == MarketRegime.RANGING.value


def test_openai_strict_schema_and_timeout_fallback(db_session, monkeypatch):
    props = set(OPENAI_PROPOSAL_JSON_SCHEMA["schema"]["properties"].keys())
    assert OPENAI_PROPOSAL_JSON_SCHEMA["strict"] is True
    assert OPENAI_PROPOSAL_JSON_SCHEMA["schema"]["additionalProperties"] is False
    assert props.isdisjoint(FORBIDDEN_AI_FIELDS)

    provider = HttpAIProvider(base_url="https://invalid.example.local", api_key="dummy", model="gpt-test", timeout=0.5)
    ctx = build_market_context(db_session, "RELIANCE")
    body = provider.build_request_body(ctx)
    assert body["response_format"]["type"] == "json_schema"

    def raise_timeout(*args, **kwargs):
        raise TimeoutError("simulated timeout")

    monkeypatch.setattr("app.ai.provider.requests.post", raise_timeout)
    fallback = provider.propose_signal_raw(ctx)
    assert fallback["action"] == "NO_TRADE"
    assert "timeout" in fallback["rationale"].lower()
