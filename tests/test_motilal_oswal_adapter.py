import pytest
from app.brokers.motilal_oswal_data import (
    MotilalOswalMarketDataAdapter,
    build_mofsl_headers,
    parse_mofsl_quote,
    parse_mofsl_scrip_master_row,
)
from app.brokers.registry import get_broker_adapter


def test_build_mofsl_headers():
    headers = build_mofsl_headers(api_key="test-key", access_token="tok_M")
    assert headers["Accept"] == "application/json"
    assert headers["User-Agent"] == "MOSL/V.1.1.0"
    assert headers["ApiKey"] == "test-key"
    assert headers["Authorization"] == "tok_M"


def test_parse_mofsl_quote():
    sample = {
        "status": "SUCCESS",
        "data": {
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "token": "2885",
            "ltp": "2945.50",
            "bestbidprice": "2945.25",
            "bestaskprice": "2945.75",
            "totaltradedquantity": "1523400",
            "open": "2910.00",
            "high": "2952.00",
            "low": "2905.00",
            "prevclose": "2912.00",
        },
    }
    q = parse_mofsl_quote(sample)
    assert q["symbol"] == "RELIANCE"
    assert q["segment"] == "NSE_CASH"
    assert q["token"] == "2885"
    assert q["ltp"] == 2945.5
    assert q["bid"] == 2945.25
    assert q["ask"] == 2945.75
    assert q["volume"] == 1523400
    assert q["source"] == "MOTILAL_OSWAL_LIVE"


def test_parse_mofsl_scrip_master_row():
    row = {
        "Exchange": "NSEFO",
        "ScripCode": "52101",
        "TradingSymbol": "NIFTY31DEC24500CE",
        "Underlying": "NIFTY",
        "OptionType": "CE",
        "StrikePrice": "24500",
        "LotSize": "75",
        "TickSize": "0.05",
    }
    parsed = parse_mofsl_scrip_master_row(row)
    assert parsed["segment"] == "NSE_INDEX_OPTION"
    assert parsed["option_type"] == "CE"
    assert parsed["lot_size"] == 75
    assert parsed["strike"] == 24500.0


def test_mofsl_adapter_quotes_and_locked_orders():
    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"exchange": "NSE", "symbol": "INFY", "token": "1594", "ltp": "1890.0"}}

    class FakeSession:
        def __init__(self):
            self.calls = []

        def post(self, url, headers=None, json=None, timeout=None):
            self.calls.append((url, headers, json))
            return FakeResp()

    sess = FakeSession()
    adapter = MotilalOswalMarketDataAdapter(api_key="k", access_token="t_M", session=sess)
    quotes = adapter.get_quotes([{"exchange": "NSE", "token": "1594"}])
    assert len(quotes) == 1
    assert quotes[0]["symbol"] == "INFY"
    assert sess.calls[0][1]["Authorization"] == "t_M"

    for method in ("place_order", "modify_order", "cancel_order"):
        with pytest.raises(NotImplementedError):
            getattr(adapter, method)()


def test_mofsl_adapter_requires_credentials_when_no_session():
    adapter = MotilalOswalMarketDataAdapter()
    with pytest.raises(RuntimeError, match="MOFSL_API_KEY"):
        adapter.get_ltp("NSE", "2885")


def test_broker_registry_resolves_motilal_and_kotak():
    mofsl = get_broker_adapter(provider_override="motilal_oswal_readonly")
    assert isinstance(mofsl, MotilalOswalMarketDataAdapter)
    assert get_broker_adapter(provider_override="none") is None
