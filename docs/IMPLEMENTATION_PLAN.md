# Implementation Plan & Milestones

> Reference roadmap for evolving the AI Trading Terminal from the current **PAPER / SHADOW ONLY** scaffold toward validated production readiness. Live trading remains hard-locked (`LIVE_TRADING_ENABLED = False`) until Milestone 7 gates are signed off.

| # | Milestone | Deliverable | Current Status | Notes / Next Steps |
|---|---|---|---|---|
| 1 | **Working dashboard** | FastAPI backend, Streamlit dashboard, database connection, and safety configuration. | **Done (live-verified)** | Full FastAPI app (`app/main.py`), SQLAlchemy 12-table schema (`app/models.py`), 6-tab Streamlit dashboard (`dashboard/Home.py`), and `LIVE_TRADING_ENABLED = False`. Installed via `pip --use-feature=truststore`, `pytest` 17/17 passed, live API + Streamlit UI smoke-tested. |
| 2 | **Market data** | Connect broker market feeds, build 5-minute candles, download instrument masters, and create the stock scanner. Deliverable: live market dashboard. | **Simulated / Partial** | `PaperBrokerAdapter` (`app/brokers/paper_broker.py`) provides a `SIMULATED_FEED`, versioned seeded instrument master, 5m candles, quotes, and scanner (`app/market/scanner.py`). **Pending:** real broker feed integration, WebSocket quote ingestion, real 5m candle builder, and exchange instrument master downloader. |
| 3 | **Strategy engine** | Implement VWAP, EMA, opening-range breakout, and option contract selection. Deliverable: strategy-generated signals. | **Partial (indicators + scanner ready)** | Pure-Python VWAP, EMA9/21, RSI14, ATR14, ORB, volume ratio (`app/market/indicators.py`), and versioned strategies (`VWAP_BREAKOUT`, `EMA_PULLBACK`, `ORB_MOMENTUM`, `LONG_OPTION_MOMENTUM`) are implemented. **Pending:** dedicated option contract selector (underlying spot → ATM/ITM strike, liquidity, expiry rollover) and standalone strategy signal runner. |
| 4 | **AI engine** | Integrate OpenAI API, structured outputs, market regime classification, and AI-generated trading proposals. Deliverable: AI decision audit. | **Scaffold ready (mock + HTTP adapter)** | Guardrails (`app/ai/guardrails.py`), SHA-256 input hashing, prompt versioning, `extra="forbid"` strict schema, `DisabledAIProvider`, `MockPaperAIProvider`, and `HttpAIProvider` (`app/ai/provider.py`) are implemented. **Pending:** OpenAI API key/model wiring, structured JSON schema validation tests against live OpenAI responses, and explicit market regime classification (trending / ranging / volatile / low-liquidity). |
| 5 | **Risk and paper execution** | Implement order state machine, risk limits, simulated fills, stop-loss, and automatic exits. Deliverable: complete paper-trading lifecycle. | **Partial (core lifecycle done)** | Deterministic risk engine (`app/risk.py`), idempotent paper orders, slippage & charges estimation, positions, square-off, closed trades ledger, and kill switch are implemented (`app/execution/paper.py`). **Pending:** full order state machine (`PENDING → OPEN → PARTIAL → FILLED → CANCELLED → REJECTED`), automated stop-loss / target / time-based exit monitoring on incoming ticks. |
| 6 | **Validation** | Historical backtesting, out-of-sample validation, and at least 4–6 weeks of paper trading. Deliverable: performance and reliability report. | **Not started** | Needs historical data loader, event-driven backtester with realistic NSE charges/slippage, walk-forward / out-of-sample split, reliability metrics, and 4–6 weeks of recorded paper/shadow logs. |
| 7 | **Compliance and live deployment** | Broker approval, applicable exchange requirements, authentication, hosting, static IP, and operational review. Deliverable: live capability only after all gates pass. | **Locked (`BLOCKED_PAPER_ONLY`)** | Tracked in [COMPLIANCE_GATE.md](COMPLIANCE_GATE.md) (broker refs: [BROKER_REFERENCES.md](BROKER_REFERENCES.md)) and exposed via `GET /compliance/gate`. Keep `LIVE_TRADING_ENABLED = False` and `LiveBrokerAdapter` locked until all approvals and audits are signed off. |

## Detailed Milestones

1. **Milestone 1 — Working dashboard**
   - Starter scaffold created.
   - FastAPI backend, Streamlit dashboard, database connection, and safety configuration.
2. **Milestone 2 — Market data**
   - Connect broker market feeds, build five-minute candles, download instrument masters, and create the stock scanner.
   - Deliverable: live market dashboard.
3. **Milestone 3 — Strategy engine**
   - Implement VWAP, EMA, opening-range breakout, and option contract selection.
   - Deliverable: strategy-generated signals.
4. **Milestone 4 — AI engine**
   - Integrate OpenAI API, structured outputs, market regime classification, and AI-generated trading proposals.
   - Deliverable: AI decision audit.
5. **Milestone 5 — Risk and paper execution**
   - Implement order state machine, risk limits, simulated fills, stop-loss, and automatic exits.
   - Deliverable: complete paper-trading lifecycle.
6. **Milestone 6 — Validation**
   - Historical backtesting, out-of-sample validation, and at least 4–6 weeks of paper trading.
   - Deliverable: performance and reliability report.
7. **Milestone 7 — Compliance and live deployment**
   - Broker approval, applicable exchange requirements, authentication, hosting, static IP, and operational review.
   - Deliverable: live capability only after all gates pass.
