# AI Trading Terminal — Detailed Project Notes & Reference Script

> **Status:** Base application completed and live-verified (**Milestone 1 DONE**; core paper/simulated foundations for **Milestones 2–5** in place).  
> **Safety Mode:** `PAPER / SHADOW ONLY` — `LIVE_TRADING_ENABLED = False` is hard-coded in `app/config.py`.  
> **Disclaimer:** Not investment advice, not a compliant production algo, and not a profitable strategy. Do not enable live execution until Milestone 7 compliance gates are signed off.

---

## 1. Purpose & Scope
An AI-assisted trading terminal built with **FastAPI + SQLAlchemy (SQLite) + Streamlit** for:
- **NSE cash equities** (allowlisted liquid universe)
- **NSE index options** (**long-only** paper mode; short/naked short options prohibited)
- **5-minute evaluation cycles** combining deterministic technical indicators, strict proposal-only AI evaluation, independent Python risk sizing, simulated paper execution, and append-only audit logging.

---

## 2. Non-Negotiable Safety Boundaries
1. `LIVE_TRADING_ENABLED = False` is hard-coded in `app/config.py` (cannot be toggled via `.env`).
2. `LiveBrokerAdapter` (`app/brokers/live_broker.py`) raises `NotImplementedError("LIVE TRADING IS DISABLED.")` for `place_order`, `modify_order`, and `cancel_order`.
3. **AI Contract (`app/ai/guardrails.py`):**
   - May propose `action`, `symbol`, `segment`, `strategy`, `rationale`, `invalidation_condition`, `source_timestamp`, `expiry`, `underlying`, `strike`, `option_type`, `timeframe`, `confidence` only.
   - Forbidden fields (`quantity`, `qty`, `lot_count`, `lots`, `leverage`, `stop_distance`, `stop_price`, `target_price`, `order_type`, `broker_params`, `broker_order_id`, `margin`, `capital_allocation`) are **rejected immediately**.
   - Strict Pydantic `extra="forbid"` schema check.
   - Rejects stale timestamps, expired contracts, non-allowlisted instruments/strategies, segment mismatches, option strike/expiry/type mismatches, and short index option proposals (`SELL`).
   - On timeout, error, or disabled provider (`AI_PROVIDER=none`), defaults safely to `NO_TRADE`.
4. **Independent Python Risk Engine (`app/risk.py`):**
   - `RISK_PER_TRADE = 0.0025` (0.25% of capital)
   - `MAX_DAILY_LOSS = 0.0075` (0.75% max daily loss)
   - `MAX_OPEN_POSITIONS = 2`
   - `MAX_CAPITAL_EXPOSURE = 0.50` (50% gross exposure cap)
   - Lot-size floor rounding, tick-size stop alignment, directional stop check, kill switch enforcement, and long-option-only enforcement.
5. **Secrets Hygiene:**
   - Never commit `.env`, API keys, Kotak Neo TOTP/MPIN/tokens, or SQLite `.db` files.
   - Never store API secrets inside the database.

---

## 3. Architecture & File Map

```text
ai_trading_terminal/
├── app/
│   ├── config.py              # Hard-coded LIVE_TRADING_ENABLED = False + env settings
│   ├── db.py                  # SQLAlchemy engine, PRAGMA foreign_keys=ON, SessionLocal
│   ├── models.py              # Full 12-table logical schema
│   ├── schemas.py             # Pydantic models + FORBIDDEN_AI_FIELDS + AIProposalPayload
│   ├── risk.py                # Deterministic Python risk engine + risk_audits writer
│   ├── compliance.py          # Compliance gate checklist (BLOCKED_PAPER_ONLY)
│   ├── main.py                # FastAPI app, lifespan seeding, all REST endpoints
│   ├── ai/
│   │   ├── guardrails.py      # SHA-256 input_hash, strict validator, ai_decisions logger
│   │   └── provider.py        # DisabledAIProvider, MockPaperAIProvider, HttpAIProvider
│   ├── brokers/
│   │   ├── base.py            # Provider-neutral BrokerAdapter protocol
│   │   ├── paper_broker.py    # SIMULATED_FEED market data, tick advance, MTM updater
│   │   └── live_broker.py     # Hard-locked placeholder (raises NotImplementedError)
│   ├── execution/
│   │   └── paper.py           # Idempotent paper orders, slippage, NSE charges, netting, close
│   └── market/
│       ├── session.py         # NSE IST hours (09:15–15:30 Mon–Fri) + paper override
│       ├── indicators.py      # Pure-Python VWAP, EMA9/21, RSI14, ATR14, ORB, spread %
│       ├── seed.py            # Idempotent bootstrap for cash/option master & strategies
│       └── scanner.py         # 5m candidate scorer + Python stop-price calculation
├── dashboard/
│   └── Home.py                # Responsive 6-tab Streamlit terminal UI (2x3 KPI grid)
├── docs/
│   ├── API_DESIGN.md          # Internal API & AI contract spec
│   ├── BROKER_REFERENCES.md   # Kotak Neo Notion documentation link & integration notes
│   ├── COMPLIANCE_GATE.md     # Mandatory 10-point live deployment checklist
│   ├── DATABASE_SCHEMA.md     # Logical schema specification
│   ├── IMPLEMENTATION_PLAN.md # 7-milestone roadmap & live status table
│   └── PROJECT_NOTES.md       # This detailed notes script
├── scripts/
│   └── run_terminal.ps1       # PowerShell helper to setup, test, and launch servers
├── tests/
│   ├── test_risk.py           # Risk sizing, kill switch, option lot & short-option tests
│   ├── test_ai_guardrails.py  # Determinism, forbidden fields, stale/strike/short rejection
│   └── test_api_and_paper.py  # Live lock + full FastAPI E2E paper lifecycle tests
├── .env.example               # Safe template (no real secrets)
├── .gitignore                 # Excludes .env, .venv, *.db, caches, keys
├── requirements.txt           # Python dependencies
└── README.md                  # Quickstart & milestone overview
```

### Data & Execution Flow

```mermaid
flowchart LR
    Feed["PaperBrokerAdapter (SIMULATED_FEED)"] --> DB["SQLite (12 Tables)"]
    DB --> Scan["5m Scanner & Indicators"]
    Scan --> AI["AI Provider (Proposal Only)"]
    AI --> Guard["Strict AI Guardrails + SHA-256 Audit"]
    Guard --> Risk["Deterministic Python Risk Engine"]
    Risk -->|Approved| Exec["Paper Execution (Idempotent)"]
    Risk -->|Rejected| Audit["risk_audits + system_events"]
    Exec --> Pos["Positions / Trades / RiskState"]
    Pos --> UI["Streamlit Dashboard (6 Tabs)"]
```

---

## 4. Database Schema (12 Tables)
Implemented in `app/models.py` using UTC timestamps and unique idempotency keys:
`instruments`, `candles`, `quotes`, `strategies`, `ai_decisions`, `signals`, `risk_audits`, `orders`, `trades`, `positions`, `risk_state`, `system_events`.

---

## 5. Milestones — Completed vs. Pending

### Milestone 1 — Working Dashboard (`DONE — Live-Verified`)
- Full FastAPI backend, 12-table SQLAlchemy schema, safe additive SQLite migrations (`app/db.py`), hard-locked `LIVE_TRADING_ENABLED = False`, 6-tab Streamlit dashboard with responsive 2×3 KPI layout.

### Milestone 2 — Market Data (`PARTIAL — Simulated Only`)
- **Completed:** `BrokerAdapter` protocol, `PaperBrokerAdapter` (`SIMULATED_FEED`), seeded cash/option master, tick advancement & auto-exit hook.
- **Pending:** Kotak Neo read-only adapter, live exchange instrument master downloader, WebSocket quotes → real 5m OHLCV candles, feed disconnect handling & broker-vs-paper reconciliation view.

### Milestone 3 — Strategy Engine (`DONE — Paper / Simulated Data`)
- **Completed:** Pure-Python indicators, standalone shared strategy engine (`app/strategies/engine.py`: `VWAP_BREAKOUT`, `EMA_PULLBACK`, `ORB_MOMENTUM`, `LONG_OPTION_MOMENTUM`), long-only option contract selector (`app/market/option_selector.py`), API routes `/strategies/evaluate/{symbol}` & `/market/options/select`.
- **Pending:** Connect to live broker feed (Milestone 2) and historical backtest validation (Milestone 6).

### Milestone 4 — AI Engine (`DONE — Mock + Strict OpenAI Schema Ready`)
- **Completed:** `MarketRegime` classifier (`app/ai/regime.py`: `TRENDING_UP`, `TRENDING_DOWN`, `RANGING`, `HIGH_VOLATILITY`, `LOW_LIQUIDITY`), persisted `regime` in `ai_decisions`, strict OpenAI `json_schema` structured outputs (`additionalProperties: False`, forbidding sizing/broker fields) + `NO_TRADE` timeout/error fallback.
- **Pending:** Wire live OpenAI API key in local `.env` and validate live LLM response quality during shadow trading.

### Milestone 5 — Risk & Paper Execution (`DONE — Paper Lifecycle Complete`)
- **Completed:** `OrderStatus` state machine (`app/execution/state_machine.py`: `PENDING → OPEN → PARTIAL → FILLED → CANCELLED → REJECTED`) with transition audit events, deterministic risk engine, idempotent fills, charges/slippage, automatic stop-loss / 2R target / 15:15 IST EOD exits (`evaluate_open_exits` + `POST /paper/exits/evaluate`), and automatic kill-switch trigger when daily loss breaches `-0.75%`.
- **Pending:** Live-feed shadow testing & broker reconciliation (Milestone 2/6).

### Milestone 6 — Validation (`NOT STARTED`)
- **Pending:** Historical candle loader, event-driven backtester reusing `app/strategies/engine.py` + `app/risk.py` + `estimate_charges`, walk-forward/OOS report, and 4–6 weeks of continuous paper/shadow trading.

### Milestone 7 — Compliance & Live Deployment (`LOCKED — BLOCKED_PAPER_ONLY`)
- **Pending:** Complete all 10 items in [COMPLIANCE_GATE.md](COMPLIANCE_GATE.md). Keep `LIVE_TRADING_ENABLED = False` and `LiveBrokerAdapter` locked until sign-off.

---

## 6. Verification Record (Base Build)
- **Python Environment:** `.venv` using Python 3.12.2.
- **Windows / Avast SSL Note:** On Windows machines where Avast Antivirus intercepts HTTPS (`CN=Avast Web/Mail Shield Root`), `pip` fails with `SSLCertVerificationError` against its bundled `certifi`. Fix without disabling TLS:
  ```powershell
  .venv\Scripts\pip.exe install --use-feature=truststore -r requirements.txt
  ```
- **Automated Tests:** `.venv\Scripts\python.exe -m pytest -v` → **17 passed, 1 warning** (18.28s).
  - Minor warning: `StarletteDeprecationWarning` regarding `httpx` vs `httpx2` in FastAPI's `TestClient`.
- **Live Server Smoke Test:**
  - FastAPI (`http://127.0.0.1:8000`): `/health` OK, `/config/safety` `PAPER_ONLY` + `live_trading_enabled: False`, 12 instruments seeded, `POST /ai/evaluate` accepted with 64-char SHA-256 hash, `/compliance/gate` `BLOCKED_PAPER_ONLY`.
  - Streamlit (`http://127.0.0.1:8501`): HTTP 200, all 6 tabs passed visual verification with zero tracebacks and zero deprecation banners.
  - UI polish applied after screenshot inspection: converted KPI strip from 6 columns to 2×3 rows, indicator strip to 3+2 rows, and Compliance Gate table to wrapped badge lines so nothing truncates at 1280×900.

---

## 7. Quick Runbook
Use the helper script [run_terminal.ps1](../scripts/run_terminal.ps1):
```powershell
# 1. Install dependencies using Windows native truststore (recommended on Windows/Avast)
.\scripts\run_terminal.ps1 -Action setup -TrustStore

# 2. Run automated test suite
.\scripts\run_terminal.ps1 -Action test

# 3. Start FastAPI backend (Terminal 1)
.\scripts\run_terminal.ps1 -Action api

# 4. Start Streamlit dashboard (Terminal 2)
.\scripts\run_terminal.ps1 -Action ui
```

---

## 8. External References
- Kotak Neo Client Documentation (Notion): https://app.notion.com/p/Client-documentation-236da70d37e280b3a979fc7be7b003bc
- SEBI: https://www.sebi.gov.in/
- NSE India: https://www.nseindia.com/
