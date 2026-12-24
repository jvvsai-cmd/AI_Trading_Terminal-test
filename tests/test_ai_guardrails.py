from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.ai.guardrails import compute_input_hash, validate_ai_output
from app.ai.provider import DisabledAIProvider, MockPaperAIProvider
from app.db import Base
from app.market.scanner import build_market_context
from app.market.seed import seed_database
from app.models import Instrument


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    seed_database(db)
    yield db
    db.close()


def test_input_hash_is_deterministic():
    ctx = {"symbol": "RELIANCE", "ltp": 2900, "nested": {"b": 2, "a": 1}}
    assert compute_input_hash(ctx) == compute_input_hash({"nested": {"a": 1, "b": 2}, "ltp": 2900, "symbol": "RELIANCE"})


def test_disabled_provider_defaults_to_no_trade(db_session):
    ctx = build_market_context(db_session, "RELIANCE")
    raw = DisabledAIProvider().propose_signal_raw(ctx)
    ok, prop, reason = validate_ai_output(raw, ctx, db_session)
    assert ok and reason is None
    assert prop.action.value == "NO_TRADE"


def test_forbidden_fields_rejected(db_session):
    ctx = build_market_context(db_session, "RELIANCE")
    raw = MockPaperAIProvider().propose_signal_raw(ctx)
    raw["quantity"] = 500
    ok, prop, reason = validate_ai_output(raw, ctx, db_session)
    assert not ok
    assert prop is None
    assert "forbidden" in reason.lower()


def test_stale_ai_timestamp_rejected(db_session):
    ctx = build_market_context(db_session, "RELIANCE")
    raw = MockPaperAIProvider().propose_signal_raw(ctx)
    raw["action"] = "BUY"
    raw["strategy"] = "VWAP_BREAKOUT"
    raw["source_timestamp"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    ok, _, reason = validate_ai_output(raw, ctx, db_session)
    assert not ok
    assert "stale" in reason.lower()


def test_short_index_option_proposal_rejected(db_session):
    opt = db_session.query(Instrument).filter(Instrument.segment == "NSE_INDEX_OPTION").first()
    ctx = build_market_context(db_session, opt.symbol)
    raw = {
        "action": "SELL",
        "symbol": opt.symbol,
        "segment": "NSE_INDEX_OPTION",
        "strategy": "LONG_OPTION_MOMENTUM",
        "rationale": "trying to sell option",
        "invalidation_condition": "none",
        "source_timestamp": ctx["timestamp"],
        "expiry": ctx["expiry"],
        "underlying": ctx["underlying"],
        "strike": ctx["strike"],
        "option_type": ctx["option_type"],
        "timeframe": "5m",
    }
    ok, _, reason = validate_ai_output(raw, ctx, db_session)
    assert not ok
    assert "short" in reason.lower()


def test_strike_mismatch_rejected(db_session):
    opt = db_session.query(Instrument).filter(Instrument.segment == "NSE_INDEX_OPTION").first()
    ctx = build_market_context(db_session, opt.symbol)
    raw = {
        "action": "BUY",
        "symbol": opt.symbol,
        "segment": "NSE_INDEX_OPTION",
        "strategy": "LONG_OPTION_MOMENTUM",
        "rationale": "wrong strike",
        "invalidation_condition": "stop",
        "source_timestamp": ctx["timestamp"],
        "expiry": ctx["expiry"],
        "underlying": ctx["underlying"],
        "strike": opt.strike + 100.0,
        "option_type": ctx["option_type"],
        "timeframe": "5m",
    }
    ok, _, reason = validate_ai_output(raw, ctx, db_session)
    assert not ok
    assert "strike" in reason.lower()
