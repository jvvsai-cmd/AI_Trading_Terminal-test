from datetime import datetime, timedelta, timezone
from app.risk import validate_signal
from app.schemas import ProposedSignal, RiskRequest, Segment, SignalAction


def make_request(**kwargs):
    signal = kwargs.pop(
        "signal",
        ProposedSignal(
            symbol="RELIANCE",
            segment=Segment.CASH,
            action=SignalAction.BUY,
            strategy="VWAP_BREAKOUT",
            rationale="test",
            source_timestamp=datetime.now(timezone.utc),
        ),
    )
    data = dict(
        signal=signal,
        reference_price=100,
        stop_price=98,
        available_capital=300000,
        instrument_lot_size=1,
        is_allowlisted=True,
        data_is_fresh=True,
        market_is_open=True,
    )
    data.update(kwargs)
    return RiskRequest(**data)


def test_risk_sizing():
    result = validate_signal(make_request())
    assert result.approved and result.quantity > 0
    assert result.estimated_risk <= 750


def test_stale_data_rejected():
    assert not validate_signal(make_request(data_is_fresh=False)).approved


def test_non_allowlisted_rejected():
    assert not validate_signal(make_request(is_allowlisted=False)).approved


def test_kill_switch_blocks_entry():
    res = validate_signal(make_request(kill_switch_active=True))
    assert not res.approved
    assert "kill switch" in res.reason.lower()


def test_max_open_positions_rejected():
    res = validate_signal(make_request(), open_positions=2)
    assert not res.approved


def test_daily_loss_limit_rejected():
    res = validate_signal(make_request(), daily_pnl=-2300.0)
    assert not res.approved


def test_lot_size_rounding_for_index_option():
    future_exp = datetime.now(timezone.utc) + timedelta(days=5)
    sig = ProposedSignal(
        symbol="NIFTY24500CE",
        segment=Segment.INDEX_OPTION,
        action=SignalAction.BUY,
        strategy="LONG_OPTION_MOMENTUM",
        rationale="long option test",
        source_timestamp=datetime.now(timezone.utc),
        expiry=future_exp,
        underlying="NIFTY",
        strike=24500.0,
        option_type="CE",
    )
    res = validate_signal(
        make_request(
            signal=sig,
            reference_price=100.0,
            stop_price=95.0,
            instrument_lot_size=75,
            option_type="CE",
            expiry=future_exp,
        )
    )
    assert res.approved
    assert res.quantity % 75 == 0
    assert res.estimated_risk <= 750


def test_short_index_option_rejected():
    future_exp = datetime.now(timezone.utc) + timedelta(days=5)
    sig = ProposedSignal(
        symbol="NIFTY24500CE",
        segment=Segment.INDEX_OPTION,
        action=SignalAction.SELL,
        strategy="LONG_OPTION_MOMENTUM",
        rationale="attempt short option",
        source_timestamp=datetime.now(timezone.utc),
        expiry=future_exp,
        underlying="NIFTY",
        strike=24500.0,
        option_type="CE",
    )
    res = validate_signal(
        make_request(
            signal=sig,
            reference_price=100.0,
            stop_price=120.0,
            instrument_lot_size=75,
            option_type="CE",
            expiry=future_exp,
        )
    )
    assert not res.approved
    assert "short" in res.reason.lower()


def test_expired_option_rejected():
    past_exp = datetime.now(timezone.utc) - timedelta(days=1)
    sig = ProposedSignal(
        symbol="NIFTY24500CE",
        segment=Segment.INDEX_OPTION,
        action=SignalAction.BUY,
        strategy="LONG_OPTION_MOMENTUM",
        rationale="expired test",
        source_timestamp=datetime.now(timezone.utc),
        expiry=past_exp,
    )
    res = validate_signal(make_request(signal=sig, reference_price=100.0, stop_price=80.0, expiry=past_exp))
    assert not res.approved
    assert "expired" in res.reason.lower()
