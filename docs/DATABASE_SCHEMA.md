# Logical database schema

| Table | Key fields | Purpose |
|---|---|---|
| instruments | exchange, token, symbol, segment, expiry, strike, option_type, lot_size, tick_size | Current instrument master |
| candles | instrument_id, timeframe, timestamp, OHLCV, source | Historical and built candles |
| quotes | instrument_id, timestamp, bid, ask, LTP, volume | Latest market snapshots |
| strategies | id, version, parameters_json, enabled | Versioned deterministic rules |
| ai_decisions | model, prompt_version, input_hash, output_json, rationale, timestamp | AI audit trail |
| signals | instrument_id, action, strategy_id, source_time, expiry | Normalized proposed signals |
| risk_audits | signal_id, approved, reason, quantity, estimated_risk | Independent risk decision |
| orders | client_order_id, broker_order_id, status, side, quantity, price | Order lifecycle |
| trades | entry_order_id, exit_order_id, gross_pnl, charges, net_pnl | Closed trades |
| positions | instrument_id, net_qty, average_price, unrealized_pnl | Current positions |
| risk_state | trade_date, realized_pnl, unrealized_pnl, exposure, kill_switch | Daily limits |
| system_events | severity, component, payload_json, timestamp | Append-only operational audit |

Use UTC timestamps, unique idempotency keys, instrument-master versioning and append-only audit events. Never store API secrets in the database.
