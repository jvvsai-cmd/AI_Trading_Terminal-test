import pytest
from app.brokers.kotak_neo_data import (
    KotakNeoMarketDataAdapter,
    batch_quote_tokens,
    parse_kotak_candles,
    parse_kotak_option_chain,
    parse_kotak_quote,
)
from app.brokers.resilience import CircuitBreaker, CircuitBreakerOpenError, CircuitState, TokenBucket


def test_circuit_breaker_opens_and_recovers():
    cb = CircuitBreaker(name="test", failure_threshold=2, success_threshold=1, recovery_timeout=0.05)
    assert cb.state == CircuitState.CLOSED

    def boom():
        raise RuntimeError("down")

    for _ in range(2):
        with pytest.raises(RuntimeError):
            cb.call(boom)
    assert cb.state == CircuitState.OPEN

    with pytest.raises(CircuitBreakerOpenError):
        cb.call(lambda: "ok")

    import time
    time.sleep(0.06)
    assert cb.call(lambda: "recovered") == "recovered"
    assert cb.state == CircuitState.CLOSED


def test_token_bucket_rate_limiter():
    bucket = TokenBucket(capacity=2, refill_rate=20.0)
    assert bucket.consume() is True
    assert bucket.consume() is True
    assert bucket.consume() is False
    bucket.acquire(timeout=0.5)


def test_batch_quote_tokens_caps_at_50():
    tokens = [{"instrument_token": str(i), "exchange_segment": "nse_cm"} for i in range(120)]
    batches = batch_quote_tokens(tokens)
    assert [len(b) for b in batches] == [50, 50, 20]


def test_parse_kotak_quote_matches_sdk_v3_sample():
    sample = {
        "exchange_token": "1333",
        "display_symbol": "HDFCBANK-EQ",
        "exchange": "nse_cm",
        "lstup_time": "1782374657",
        "ltp": "801.6000",
        "last_volume": "30043533",
        "open_int": "0",
        "ohlc": {"open": "798.5000", "high": "804.4500", "low": "796.0000", "close": "793.2000"},
        "depth": {
            "buy": [{"price": "801.6000", "quantity": "1733", "orders": "4"}],
            "sell": [{"price": "801.6500", "quantity": "500", "orders": "2"}],
        },
    }
    q = parse_kotak_quote(sample)
    assert q["symbol"] == "HDFCBANK"
    assert q["segment"] == "NSE_CASH"
    assert q["ltp"] == 801.6
    assert q["bid"] == 801.6
    assert q["ask"] == 801.65
    assert q["source"] == "KOTAK_NEO_LIVE"


def test_parse_kotak_candles_positional_rows():
    sample = {
        "status": "success",
        "interval": "5min",
        "data": {
            "candles": [
                ["2026-08-20T09:15:00+0530", 12009.9, 12019.35, 12001.25, 12001.5, 163275, None],
            ]
        },
    }
    rows = parse_kotak_candles(sample)
    assert len(rows) == 1
    assert rows[0]["open"] == 12009.9
    assert rows[0]["volume"] == 163275
    assert rows[0]["oi"] is None


def test_parse_kotak_option_chain_uses_dynamic_lot_size():
    sample = {
        "data": {
            "common_data": {"mktLot": "65", "unlSymbol": "NIFTY", "expiryDt": "2026-06-23"},
            "call": [
                {
                    "instrument": {
                        "neoSymbol": "nse_fo|71472",
                        "symbol": "NIFTY26JUN22250CE",
                        "optionType": "CE",
                        "strikePrice": "22250",
                        "moneyness": "ATM",
                    },
                    "quote": {"ltp": "166.7500", "volume": 225431505},
                    "openInterest": {"current": 10715645, "changePct": -21.48},
                }
            ],
            "put": [],
        }
    }
    parsed = parse_kotak_option_chain(sample)
    assert parsed["lot_size"] == 65
    assert parsed["options_mode"] == "LONG_ONLY_PAPER"
    assert parsed["calls"][0]["allowed_action"] == "BUY"
    assert parsed["calls"][0]["strike"] == 22250.0


def test_kotak_readonly_adapter_locks_live_orders_and_batches_quotes():
    class FakeNeoClient:
        def __init__(self):
            self.calls = 0

        def quotes(self, instrument_tokens, quote_type="all"):
            self.calls += 1
            return [
                {"exchange_token": t["instrument_token"], "display_symbol": f"S{t['instrument_token']}-EQ", "exchange": "nse_cm", "ltp": "100.0"}
                for t in instrument_tokens
            ]

    fake = FakeNeoClient()
    adapter = KotakNeoMarketDataAdapter(client=fake)
    tokens = [{"instrument_token": str(i), "exchange_segment": "nse_cm"} for i in range(75)]
    quotes = adapter.get_quotes(tokens)
    assert len(quotes) == 75
    assert fake.calls == 2  # 50 + 25

    for method in ("place_order", "modify_order", "cancel_order"):
        with pytest.raises(NotImplementedError):
            getattr(adapter, method)()
