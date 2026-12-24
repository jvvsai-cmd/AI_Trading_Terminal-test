# Broker References

> External broker documentation and SDK patterns saved for **Milestone 2 (Read-Only Market Data)** and **Milestone 7 (Compliance & Live Deployment)**. **Live trading remains hard-locked (`LIVE_TRADING_ENABLED = False`)** until written broker approval and all compliance gates in [COMPLIANCE_GATE.md](COMPLIANCE_GATE.md) are signed off.

## Kotak Neo Links
- **Trade API Terms & Conditions (legal/compliance reference):** https://www.kotakneo.com/disclaimer/trade-api-tnc/
  - *Status:* Saved as reference (page text not fetched/reviewed in this repo; not legal advice — must be reviewed under Milestone 7 before any live deployment).
- **Official Python SDK (MIT License, v3.0.15):** https://github.com/Kotak-Neo/kotak-neo-python (`pip install kotakneoapi`)
- **Client Documentation (Notion):** https://app.notion.com/p/Client-documentation-236da70d37e280b3a979fc7be7b003bc

## Key SDK Findings Applied (`kotak-neo-python` v3.0.15)
1. **Market Data Auth (No 2FA Needed for Read-Only Feeds):**
   - `quotes()`, `scrip_master()`, `historical_data()`, `expiries()`, and `option_chain()` require **only `NEO_CONSUMER_KEY`** (`Authorization` header). No TOTP/MPIN trading session is required for read-only paper/shadow data.
   - TOTP + MPIN (`totp_login` + `totp_validate`) is only needed for portfolio/order feeds and live trading (kept disabled until Milestone 7).
2. **Exchange Segments:** `nse_cm` (cash equities), `nse_fo` (index options/futures), `bse_cm`, `bse_fo`, `mcx_fo`.
3. **Quotes API Constraints:**
   - Max **50 instrument tokens per call**, rate-limited to **25 req/sec** (`0.04s` pacing).
   - Handled in `app/brokers/kotak_neo_data.py` via `batch_quote_tokens()` and `TokenBucket`.
4. **Scrip Master CSV:**
   - `scrip_master()` returns **daily date-stamped URLs** (e.g., `transformed-v1/nse_cm-v1.csv`, `transformed/nse_fo.csv`). Always resolve dynamically; never hardcode URLs or lot sizes.
5. **Historical Candles (`historical_data`):**
   - Format: `neosymbol="nse_cm|1333"`, `interval="5min"` (max **30 days** for 1m/3m/5m).
   - Positional row format: `[timestamp, open, high, low, close, volume, oi]` (`oi` not yet populated in Phase 1).
   - Handles HTTP `429` with `Retry-After` / `X-RateLimit-*` under `rateLimit` key.
6. **Option Chain (`option_chain`):**
   - Returns `common_data` (`mktLot`, `unlSymbol`, `expiryDt`), `call[]`, `put[]` with `neoSymbol`, `symbol`, `strikePrice`, `moneyness`, `quote`, and server-computed `openInterest`.
   - Always read `mktLot` dynamically (e.g., NIFTY sample shows `65`, never hardcode `75`).
7. **SFeed WebSocket & Reliability:**
   - Modern async `create_websocket()` (`SFeedScrip`, `SFeedMarketStatus`), backend limit of **5 concurrent WebSocket connections per account**.
   - Resilience patterns (Circuit Breaker + Token Bucket rate limiter) adapted into `app/brokers/resilience.py`.

## Security Note
- Never store `NEO_CONSUMER_KEY`, `MOFSL_API_KEY`, `MOFSL_ACCESS_TOKEN`, TOTP secrets, MPIN, mobile number, UCC, or access tokens in source code, Git, or SQLite. Read strictly from `.env`.
- Note: Both `KotakNeoMarketDataAdapter` and `MotilalOswalMarketDataAdapter` are **read-only** and explicitly raise `NotImplementedError("LIVE TRADING IS DISABLED.")` for any order method.

---

## Motilal Oswal (MO API / MOFSL)
- **Official MO API Portal:** https://invest.motilaloswal.com/moAPI/
- **Base URL:** `https://openapi.motilaloswal.com` (override via `MOFSL_BASE_URL` in `.env` if using UAT or a newer API tier).
- **Mandatory Headers:** `Accept: application/json`, `Content-Type: application/json`, `User-Agent: MOSL/V.1.1.0`, `ApiKey`, and `Authorization` (daily session token).
- **Key Operational Notes:**
  - Uses numerical internal **tokens** from the Scrip Master rather than bare ticker symbols.
  - Session tokens expire daily and typically require a **whitelisted static IP**.
  - Verify exact REST endpoint sub-paths against your MO API portal version before live-feed testing.
- **Read-Only Plugin:** `app/brokers/motilal_oswal_data.py` (selectable via `BROKER_PROVIDER=motilal_oswal_readonly` in `app/brokers/registry.py`).
- **Disclaimer:** There is no official Motilal Oswal plugin in the Antigravity Marketplace; this is an in-app broker adapter plugin following the same safety boundaries as Kotak Neo.
