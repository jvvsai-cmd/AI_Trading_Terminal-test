"""Read-only Motilal Oswal (MO API / MOFSL) market data plugin (NO live order execution).

Official portal: https://invest.motilaloswal.com/moAPI/
- Uses standard REST calls over `requests` with mandatory MOFSL headers.
- Reuses shared `CircuitBreaker` and `TokenBucket` from `app/brokers/resilience.py`.
- All live order methods are permanently locked (`NotImplementedError`).
- Exact endpoint paths may vary by your MO API / XTS account version — override via
  `.env` (`MOFSL_BASE_URL`) and verify against your portal docs before live-feed testing.
"""

from datetime import datetime, timezone
from typing import Any
import requests
from app.brokers.resilience import CircuitBreaker, TokenBucket

DEFAULT_MOFSL_BASE_URL = "https://openapi.motilaloswal.com"
DEFAULT_MOFSL_USER_AGENT = "MOSL/V.1.1.0"
MOFSL_RATE_LIMIT_RPS = 10.0

SEGMENT_TO_MOFSL = {
    "NSE_CASH": "NSE",
    "NSE_INDEX_OPTION": "NSEFO",
}
MOFSL_TO_SEGMENT = {v: k for k, v in SEGMENT_TO_MOFSL.items()}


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


def build_mofsl_headers(
    api_key: str | None = None,
    access_token: str | None = None,
    user_agent: str = DEFAULT_MOFSL_USER_AGENT,
) -> dict[str, str]:
    """Build standard MOFSL REST request headers (never log token values)."""
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
    }
    if api_key:
        headers["ApiKey"] = api_key
    if access_token:
        headers["Authorization"] = access_token
    return headers


def parse_mofsl_quote(raw: dict[str, Any], default_exchange: str = "NSE") -> dict[str, Any]:
    """Normalize a MOFSL quote/LTP/OHLC payload into the terminal's standard quote schema."""
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    exchange = str(data.get("exchange") or default_exchange).upper()
    symbol = str(data.get("symbol") or data.get("tradingsymbol") or data.get("scripcode") or "UNKNOWN").upper()
    token = str(data.get("token") or data.get("scripcode") or "")

    ltp = _safe_float(data.get("ltp") or data.get("lasttradedprice") or data.get("close"))
    bid = _safe_float(data.get("bid") or data.get("bestbidprice"), default=ltp)
    ask = _safe_float(data.get("ask") or data.get("bestaskprice"), default=ltp)

    return {
        "token": token,
        "symbol": symbol,
        "display_symbol": symbol,
        "segment": MOFSL_TO_SEGMENT.get(exchange, "NSE_CASH"),
        "bid": bid,
        "ask": ask,
        "ltp": ltp,
        "volume": _safe_int(data.get("volume") or data.get("totaltradedquantity")),
        "open_interest": _safe_int(data.get("openinterest") or data.get("oi")),
        "ohlc": {
            "open": _safe_float(data.get("open")),
            "high": _safe_float(data.get("high")),
            "low": _safe_float(data.get("low")),
            "close": _safe_float(data.get("close") or data.get("prevclose")),
        },
        "timestamp": str(data.get("timestamp") or datetime.now(timezone.utc).isoformat()),
        "source": "MOTILAL_OSWAL_LIVE",
    }


def parse_mofsl_scrip_master_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Motilal Oswal scrip master record with dynamic lot/tick size."""
    exchange = str(row.get("exchange") or row.get("Exchange") or "NSE").upper()
    segment = MOFSL_TO_SEGMENT.get(exchange, "NSE_CASH")
    raw_sym = str(row.get("symbol") or row.get("TradingSymbol") or row.get("scripname") or "").strip().upper()
    token = str(row.get("token") or row.get("ScripCode") or row.get("scripcode") or "").strip()
    opt_type = str(row.get("optiontype") or row.get("OptionType") or "").strip().upper() or None
    if opt_type not in ("CE", "PE"):
        opt_type = None

    return {
        "exchange": exchange,
        "token": token,
        "symbol": raw_sym,
        "segment": segment,
        "underlying": str(row.get("underlying") or row.get("Underlying") or raw_sym).strip().upper(),
        "expiry": row.get("expiry") or row.get("ExpiryDate") or None,
        "strike": _safe_float(row.get("strike") or row.get("StrikePrice")) or None,
        "option_type": opt_type,
        "lot_size": max(1, _safe_int(row.get("lotsize") or row.get("LotSize") or row.get("boardlotqty"), default=1)),
        "tick_size": _safe_float(row.get("ticksize") or row.get("TickSize"), default=0.05) or 0.05,
        "trading_status": "ACTIVE",
        "source": "MOTILAL_OSWAL_SCRIP_MASTER",
    }


class MotilalOswalMarketDataAdapter:
    """Read-only Motilal Oswal (MO API) adapter with rate limiting and circuit breaker.

    Live order execution methods are permanently locked until Milestone 7 compliance sign-off.
    """

    def __init__(
        self,
        api_key: str | None = None,
        access_token: str | None = None,
        client_code: str | None = None,
        base_url: str = DEFAULT_MOFSL_BASE_URL,
        timeout_seconds: float = 8.0,
        session: Any | None = None,
    ):
        self.api_key = api_key
        self.access_token = access_token
        self.client_code = client_code
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._session = session
        self._rate_limiter = TokenBucket(capacity=int(MOFSL_RATE_LIMIT_RPS), refill_rate=MOFSL_RATE_LIMIT_RPS)
        self._circuit = CircuitBreaker(name="motilal_oswal_market_data", failure_threshold=5, recovery_timeout=60.0)

    def _ensure_configured(self) -> None:
        if self._session is None and (not self.api_key or not self.access_token):
            raise RuntimeError(
                "MOFSL_API_KEY and MOFSL_ACCESS_TOKEN are required in .env "
                "(Motilal Oswal read-only market data disabled)."
            )

    def _headers(self) -> dict[str, str]:
        return build_mofsl_headers(api_key=self.api_key, access_token=self.access_token)

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._ensure_configured()
        self._rate_limiter.acquire()
        client = self._session or requests

        def _do_request() -> dict[str, Any]:
            resp = client.post(
                f"{self.base_url}{path}",
                headers=self._headers(),
                json=payload,
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            return resp.json()

        return self._circuit.call(_do_request)

    def get_ltp(self, exchange: str, token: str, endpoint_path: str = "/rest/report/v1/getindexltpdata") -> dict[str, Any]:
        """Fetch LTP for a single exchange token (verify path against your MO API portal version)."""
        raw = self._post(endpoint_path, {"exchange": exchange.upper(), "token": str(token)})
        return parse_mofsl_quote(raw, default_exchange=exchange)

    def get_quotes(
        self,
        instruments: list[dict[str, str]],
        endpoint_path: str = "/rest/secure/v1/market/quote",
    ) -> list[dict[str, Any]]:
        """Fetch normalized quotes for a list of `{exchange, token}` dicts."""
        out: list[dict[str, Any]] = []
        for item in instruments:
            ex = str(item.get("exchange", "NSE")).upper()
            tok = str(item.get("token", ""))
            raw = self._post(endpoint_path, {"exchange": ex, "token": tok})
            out.append(parse_mofsl_quote(raw, default_exchange=ex))
        return out

    # Hard-locked live order methods — identical safety boundary as LiveBrokerAdapter.
    def place_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def modify_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")

    def cancel_order(self, *args, **kwargs):
        raise NotImplementedError("LIVE TRADING IS DISABLED.")
