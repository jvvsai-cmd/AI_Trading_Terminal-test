# Broker References

> External broker documentation saved for reference during Milestone 2 (Market Data) and Milestone 7 (Compliance & Live Deployment). **Live trading remains disabled (`LIVE_TRADING_ENABLED = False`)** until written broker approval and all compliance gates in [COMPLIANCE_GATE.md](COMPLIANCE_GATE.md) are signed off.

## Kotak Neo
- **Client Documentation (Notion):** https://app.notion.com/p/Client-documentation-236da70d37e280b3a979fc7be7b003bc
- **Status:** Saved as reference (page contents have not been fetched or reviewed yet in this repo).
- **Planned Use (against `app/brokers/base.py`):**
  - Milestone 2: instrument master download, authentication flow (read-only market data), historical/intraday candles, WebSocket live quotes, and order/trade/position book reconciliation.
  - Milestone 7: verify Kotak Neo API algo-tagging rules, order-rate thresholds, permitted order types, static-IP/hosting requirements, and written approval for this AI-assisted architecture.
- **Security Note:** Never store Kotak Neo credentials, TOTP secrets, MPIN, consumer keys, or access tokens in source code or SQLite. Use `.env` / secret management when integrating later.
