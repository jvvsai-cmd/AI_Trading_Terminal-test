# AI Trading Terminal (Paper / Shadow Only)

**PAPER / SHADOW ONLY. Live trading is hard-locked and disabled (`LIVE_TRADING_ENABLED = False`).**

A FastAPI + SQLAlchemy + Streamlit trading terminal for **NSE cash equities** and **NSE long index options**, featuring:
- 5-minute candle evaluation & deterministic indicator scanner (VWAP, EMA9/21, RSI14, ATR14, volume ratio, ORB, spread check)
- Simulated market data adapter (`SIMULATED_FEED`) implementing the provider-neutral `BrokerAdapter` protocol
- Strict proposal-only AI layer with SHA-256 input hashing, prompt versioning, `extra="forbid"` schema guardrails, forbidden-field rejection, option-contract matching, long-only enforcement, and safe `NO_TRADE` fallback on timeout/outage/disabled mode
- Independent deterministic Python risk engine (0.25% risk/trade, 0.75% max daily loss, max 2 open positions, 50% max exposure, lot-size/tick-size rounding, kill switch, long-option-only enforcement)
- Paper execution adapter with idempotency keys, slippage/charges estimation, position netting/square-off, trade ledger, and daily `risk_state` tracking
- Full 12-table logical database schema (`instruments`, `candles`, `quotes`, `strategies`, `ai_decisions`, `signals`, `risk_audits`, `orders`, `trades`, `positions`, `risk_state`, `system_events`)
- Append-only operational audit events and compliance gate endpoint
- Responsive 6-tab Streamlit dashboard

## Milestone Status Summary

| # | Milestone | Status | Pending Highlights |
|---|---|---|---|
| 1 | Working dashboard | **Done (live-verified)** | Complete (`pytest` 17/17 passed, live API + UI smoke-tested) |
| 2 | Market data | **Partial (simulated)** | Kotak Neo read-only adapter, instrument master downloader, WebSocket quotes, real 5m candles |
| 3 | Strategy engine | **Done (paper/sim)** | Shared `app/strategies/engine.py` + `app/market/option_selector.py` live; plug in real feed in M2 |
| 4 | AI engine | **Done (mock + schema)** | Regime classifier + strict OpenAI JSON schema ready; wire live OpenAI key in `.env` |
| 5 | Risk & paper execution | **Done (paper lifecycle)** | Order state machine, auto SL/target/EOD exits, auto kill-switch on `-0.75%` verified |
| 6 | Validation | **Not started** | Backtester, walk-forward OOS report, 4–6 weeks paper/shadow trading |
| 7 | Compliance & live | **Locked (`BLOCKED_PAPER_ONLY`)** | Written broker approval, SEBI/exchange rules, static IP, security & audit review |

See [docs/PROJECT_NOTES.md](docs/PROJECT_NOTES.md) for the full detailed notes script and [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) for milestone tracking.

## Safety Boundaries
- `LIVE_TRADING_ENABLED = False` is hard-coded in `app/config.py` (cannot be overridden by `.env`).
- `LiveBrokerAdapter` raises `NotImplementedError("LIVE TRADING IS DISABLED.")` for `place_order`, `modify_order`, and `cancel_order`.
- AI may propose `action`, `symbol`, `segment`, `strategy`, `rationale`, `invalidation_condition`, `expiry`, `underlying`, `strike`, `option_type`, `confidence` only. Forbidden fields (`quantity`, `qty`, `leverage`, `stop_distance`, `stop_price`, `broker_params`, etc.) are rejected immediately.
- Index options are **long-only paper strategies**; short options are blocked in both AI guardrails and the risk engine.
- API secrets are never stored in the database or committed to Git.

## Setup & Run
Using PowerShell helper script:
```powershell
.\scripts\run_terminal.ps1 -Action setup -TrustStore   # -TrustStore uses Windows native cert store
.\scripts\run_terminal.ps1 -Action test
.\scripts\run_terminal.ps1 -Action api                 # Terminal 1 -> http://127.0.0.1:8000/docs
.\scripts\run_terminal.ps1 -Action ui                  # Terminal 2 -> http://127.0.0.1:8501
```

Or manually:
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # On Windows behind Avast/TLS inspection: add --use-feature=truststore
copy .env.example .env            # or cp .env.example .env on macOS/Linux
uvicorn app.main:app --reload
streamlit run dashboard/Home.py
pytest -v
```

## Key API Endpoints
- `GET /health`, `GET /config/safety`, `GET /compliance/gate`
- `GET /market/universe`, `GET /market/candidates`, `GET /market/candles/{symbol}`, `POST /market/simulate-tick`
- `POST /ai/evaluate` (proposal only)
- `POST /signals`, `GET /signals`
- `POST /risk/validate`, `GET /risk/state`
- `POST /paper/orders`, `POST /paper/orders/quick`, `GET /paper/orders`
- `GET /paper/positions`, `POST /paper/positions/{id}/close`, `GET /paper/trades`
- `GET /audit/decisions`
- `POST /system/kill-switch`
- `POST /scheduler/run-cycle`

## References & Compliance
- [docs/PROJECT_NOTES.md](docs/PROJECT_NOTES.md) — detailed notes script, architecture, verification log & runbook
- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) — 7-milestone roadmap & status
- [docs/BROKER_REFERENCES.md](docs/BROKER_REFERENCES.md) — Kotak Neo reference documentation link
- [docs/COMPLIANCE_GATE.md](docs/COMPLIANCE_GATE.md) — mandatory pre-live checklist
- [docs/API_DESIGN.md](docs/API_DESIGN.md) & [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md)

This application is not investment advice, a compliant production algo, or a profitable strategy.
