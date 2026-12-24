# API and integration design

## Internal API
- GET `/health`
- GET `/config/safety`
- GET `/market/universe`
- GET `/market/candidates`
- POST `/ai/evaluate` (proposal only)
- POST `/signals`
- POST `/risk/validate`
- POST `/paper/orders`
- GET `/paper/orders`
- GET `/audit/decisions`
- POST `/system/kill-switch`

## Broker adapter
Provider-neutral adapter should support instrument master, historical candles, WebSocket quotes, positions, order book, trade book and order updates. Live order methods remain unavailable until the compliance gate is approved.

## AI contract
Input: timestamped validated market context and allowlisted strategies.
Output: strict schema containing action, exact instrument identifier, strategy, rationale, invalidation condition and expiry.
AI must not choose quantity, leverage, stop distance or broker order parameters. Python calculates and validates these independently.

Reject malformed, stale, expired, non-allowlisted or mismatched instrument/expiry/strike output. On timeout or model outage, default to NO_TRADE.

## NSE index options
Use current exchange instrument master. Validate underlying, expiry, strike, CE/PE, lot size, tick size, liquidity and trading status. Begin with long-option paper strategies only. No naked short options. Production requires broker RMS/margin integration and payoff/expiry/exercise controls.
