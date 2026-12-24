"""Read-only Kotak Neo market data adapter (NO live order execution).

Based on Kotak Neo Python SDK v3.0.15 API contracts (MIT):
- Market data methods (`quotes`, `scrip_master`, `historical_data`, `option_chain`)
  only require `NEO_CONSUMER_KEY` (no TOTP/MPIN trading session needed).
- Live quotes API limit: max 50 instrument tokens/call, 25 requests/second.
- Historical candle format: positional `[timestamp, open, high, low, close, volume, oi]`.
- Scrip master returns daily date-stamped URLs (never hardcode filenames or lot sizes).
"""

from datetime import datetime, timezone
from typing import Any
from app.brokers.resilience import CircuitBreaker, TokenBucket

MAX_QUOTE_BATCH_SIZE = 50
QUOTE_RATE_LIMIT_RPS = 25.0

SEGMENT_TO_KOTAK = {
    "NSE_CASH": "nse_cm",
    "NSE_INDEX_OPTION": "nse_fo",
}
KOTAK_TO_SEGMENT = {v: k for k, v in SEGMENT_TO_KOTAK.items()}


def batch_quote_tokens(
    instrument_tokens: list[dict[str, str]],
    batch_size: int = MAX_QUOTE_BATCH_SIZE,
) -> list[list[dict[str, str]]]:
    """Split Kotak Neo quote tokens into chunks <= 50 per backend API contract."""
    if batch_size <= 0 or batch_size > MAX_QUOTE_BATCH_SIZE:
        batch_size = MAX_QUOTE_BATCH_SIZE
    return [instrument_tokens[i : i + batch_size] for i in range(0, len(instrument_tokens), batch_size)]


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value)) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def parse_kotak_quote(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Kotak Neo `quotes()` item into the terminal's standard quote schema."""
    depth = raw.get("depth") or {}
    buys = depth.get("buy") or []
    sells = depth.get("sell") or []
    ltp = _safe_float(raw.get("ltp"))
    bid = _safe_float(buys[0].get("price"), default=ltp) if buys else ltp
    ask = _safe_float(sells[0].get("price"), default=ltp) if sells else ltp

    epoch_raw = raw.get("lstup_time")
    if epoch_raw not in (None, ""):
        try:
            ts = datetime.fromtimestamp(float(epoch_raw), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            ts = datetime.now(timezone.utc).isoformat()
    else:
        ts = datetime.now(timezone.utc).isoformat()

    kotak_seg = str(raw.get("exchange", "nse_cm")).lower()
    raw_sym = str(raw.get("display_symbol") or raw.get("exchange_token") or "UNKNOWN")
    clean_sym = raw_sym[:-3] if raw_sym.upper().endswith("-EQ") else raw_sym

    return {
        "token": str(raw.get("exchange_token", "")),
        "symbol": clean_sym.upper(),
        "display_symbol": raw_sym,
        "segment": KOTAK_TO_SEGMENT.get(kotak_seg, "NSE_CASH"),
        "bid": bid,
        "ask": ask,
        "ltp": ltp,
        "volume": _safe_int(raw.get("last_volume")),
        "open_interest": _safe_int(raw.get("open_int")),
        "ohlc": {
            "open": _safe_float((raw.get("ohlc") or {}).get("open")),
            "high": _safe_float((raw.get("ohlc") or {}).get("high")),
            "low": _safe_float((raw.get("ohlc") or {}).get("low")),
            "close": _safe_float((raw.get("ohlc") or {}).get("close")),
        },
        "timestamp": ts,
        "source": "KOTAK_NEO_LIVE",
    }


def parse_kotak_candles(response: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Kotak Neo `historical_data()` positional rows `[ts, o, h, l, c, v, oi]`."""
    rows = ((response.get("data") or {}).get("candles")) or []
    candles: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        candles.append({
            "timestamp": str(row[0]),
            "open": _safe_float(row[1]),
            "high": _safe_float(row[2]),
            "low": _safe_float(row[3]),
            "close": _safe_float(row[4]),
            "volume": _safe_int(row[5]),
            "oi": _safe_int(row[6]) if len(row) > 6 and row[6] is not None else None,
            "source": "KOTAK_NEO_HISTORICAL",
        })
    return candles


def parse_kotak_option_chain(response: dict[str, Any]) -> dict[str, Any]:
    """Normalize Kotak Neo `option_chain()` JSON with dynamic `mktLot` (never hardcoded)."""
    data = response.get("data") or {}
    common = data.get("common_data") or {}
    lot_size = _safe_int(common.get("mktLot"), default=1)
    underlying = str(common.get("unlSymbol") or "").upper()
    expiry = common.get("expiryDt")

    def _map_side(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in items:
            inst = entry.get("instrument") or {}
            quote = entry.get("quote") or {}
            oi = entry.get("openInterest") or {}
            out.append({
                "neo_symbol": inst.get("neoSymbol"),
                "symbol": str(inst.get("symbol") or "").upper(),
                "underlying": underlying,
                "expiry": expiry,
                "option_type": inst.get("optionType"),
                "strike": _safe_float(inst.get("strikePrice")),
                "moneyness": inst.get("moneyness"),
                "lot_size": lot_size,
                "ltp": _safe_float(quote.get("ltp")),
                "volume": _safe_int(quote.get("volume")),
                "open_interest": _safe_int(oi.get("current")),
                "oi_change_pct": _safe_float(oi.get("changePct")),
                "allowed_action": "BUY",  # strictly long-only paper mode
                "source": "KOTAK_NEO_LIVE",
            })
        return out

    return {
        "underlying": underlying,
        "expiry": expiry,
        "lot_size": lot_size,
        "options_mode": "LONG_ONLY_PAPER",
        "calls": _map_side(data.get("call") or []),
        "puts": _map_side(data.get("put") or []),
    }


class KotakNeoMarketDataAdapter:
    """Read-only Kotak Neo adapter implementing market data retrieval safely.

    Order placement, modification, and cancellation are permanently locked.
    """

    def __init__(
        self,
        consumer_key: str | None = None,
        environment: str = "prod",
        client: Any | None = None,
    ):
        self.consumer_key = consumer_key
        self.environment = environment
        self._client = client
        self._rate_limiter = TokenBucket(capacity=int(QUOTE_RATE_LIMIT_RPS), refill_rate=QUOTE_RATE_LIMIT_RPS)
        self._circuit = CircuitBreaker(name="kotak_neo_market_data", failure_threshold=5, recovery_timeout=60.0)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.consumer_key:
            raise RuntimeError("NEO_CONSUMER_KEY is not configured in .env (read-only market data disabled).")
        try:
            from neo_api_client import NeoAPI
        except ImportError as exc:
            raise RuntimeError(
                "Optional package 'kotakneoapi' is not installed. Run: pip install kotakneoapi"
            ) from exc
        self._client = NeoAPI(consumer_key=self.consumer_key, environment=self.environment)
        return self._client

    def get_scrip_master_url(self, exchange_segment: str = "nse_cm") -> Any:
        client = self._get_client()
        self._rate_limiter.acquire()
        return self._circuit.call(client.scrip_master, exchange_segment=exchange_segment)

    def get_quotes(self, instrument_tokens: list[dict[str, str]], quote_type: str = "all") -> list[dict[str, Any]]:
        """Fetch quotes in <=50 token batches paced to <=25 req/s via TokenBucket + CircuitBreaker."""
        client = self._get_client()
        normalized: list[dict[str, Any]] = []
        for batch in batch_quote_tokens(instrument_tokens):
            self._rate_limiter.acquire()
            raw_list = self._circuit.call(client.quotes, instrument_tokens=batch, quote_type=quote_type)
            if isinstance(raw_list, list):
                normalized.extend(parse_kotak_quote(item) for item in raw_list)
        return normalized

    def get_historical_candles(
        self,
        neosymbol: str,
        interval: str = "5min",
        from_date: str = "",
        to_date: str = "",
    ) -> list[dict[str, Any]]:
        client = self._get_client()
        self._rate_limiter.acquire()
        raw = self._circuit.call(
            client.historical_data,
            neosymbol=neosymbol,
            interval=interval,
            from_date=from_date,
            to_date=to_date,
        )
        return parse_kotak_candles(raw)

    def get_option_chain(
        self,
        underlying: str,
        expiry: str | None = None,
        exchange: str = "nse_fo",
        count: int = 40,
    ) -> dict[str, Any]:
        client = self._get_client()
        self._rate_limiter.acquire()
        raw = self._circuit.call(
            client.option_chain,
            exchange=exchange,
            underlying=underlying,
            expiry=expiry,
            instrument_type="option",
            count=count,
        )
        return parse_kotak_option_chain(raw)

    # Hard-locked live order methods — identical boundary as LiveBrokerAdapter.
    def place_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def modify_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def cancel_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")
