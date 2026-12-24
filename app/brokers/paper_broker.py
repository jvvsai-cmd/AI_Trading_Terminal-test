import random
from datetime import datetime, timedelta, timezone
from typing import Any
from sqlalchemy.orm import Session
from app.market.indicators import round_to_tick
from app.models import Candle, Instrument, PaperOrder, Position, Quote, RiskState, Trade


class PaperBrokerAdapter:
    """Simulated NSE market data and read-only book adapter (SIMULATED_FEED)."""

    def __init__(self, db: Session):
        self.db = db

    def get_instruments(self) -> list[dict[str, Any]]:
        rows = self.db.query(Instrument).order_by(Instrument.segment, Instrument.symbol).all()
        return [
            {
                "id": r.id,
                "exchange": r.exchange,
                "token": r.token,
                "symbol": r.symbol,
                "segment": r.segment,
                "underlying": r.underlying,
                "expiry": r.expiry.isoformat() if r.expiry else None,
                "strike": r.strike,
                "option_type": r.option_type,
                "lot_size": r.lot_size,
                "tick_size": r.tick_size,
                "trading_status": r.trading_status,
                "is_allowlisted": r.is_allowlisted,
                "version": r.version,
                "source": "SIMULATED_FEED",
            }
            for r in rows
        ]

    def get_historical_candles(
        self, symbol: str, timeframe: str = "5m", limit: int = 40
    ) -> list[dict[str, Any]]:
        inst = self.db.query(Instrument).filter(Instrument.symbol == symbol.upper()).first()
        if not inst:
            return []
        rows = (
            self.db.query(Candle)
            .filter(Candle.instrument_id == inst.id, Candle.timeframe == timeframe)
            .order_by(Candle.timestamp.desc())
            .limit(limit)
            .all()
        )
        rows.reverse()
        return [
            {
                "timestamp": r.timestamp.isoformat(),
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume,
                "source": r.source,
            }
            for r in rows
        ]

    def get_quotes(self, symbols: list[str] | None = None) -> list[dict[str, Any]]:
        q = self.db.query(Instrument)
        if symbols:
            q = q.filter(Instrument.symbol.in_([s.upper() for s in symbols]))
        out: list[dict[str, Any]] = []
        for inst in q.all():
            latest = (
                self.db.query(Quote)
                .filter(Quote.instrument_id == inst.id)
                .order_by(Quote.timestamp.desc())
                .first()
            )
            if latest:
                out.append({
                    "symbol": inst.symbol,
                    "segment": inst.segment,
                    "bid": latest.bid,
                    "ask": latest.ask,
                    "ltp": latest.ltp,
                    "volume": latest.volume,
                    "timestamp": latest.timestamp.isoformat(),
                    "source": latest.source,
                })
        return out

    def get_positions(self) -> list[dict[str, Any]]:
        rows = self.db.query(Position).filter(Position.net_qty != 0).all()
        return [
            {
                "symbol": r.symbol,
                "segment": r.segment,
                "side": r.side,
                "net_qty": r.net_qty,
                "average_price": r.average_price,
                "last_price": r.last_price,
                "stop_price": r.stop_price,
                "unrealized_pnl": r.unrealized_pnl,
                "realized_pnl": r.realized_pnl,
            }
            for r in rows
        ]

    def get_order_book(self) -> list[dict[str, Any]]:
        rows = self.db.query(PaperOrder).order_by(PaperOrder.id.desc()).limit(100).all()
        return [
            {
                "id": r.id,
                "client_order_id": r.client_order_id,
                "symbol": r.symbol,
                "segment": r.segment,
                "side": r.side,
                "quantity": r.quantity,
                "fill_price": r.fill_price,
                "status": r.status,
            }
            for r in rows
        ]

    def get_trade_book(self) -> list[dict[str, Any]]:
        rows = self.db.query(Trade).order_by(Trade.id.desc()).limit(100).all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "side": r.side,
                "quantity": r.quantity,
                "entry_price": r.entry_price,
                "exit_price": r.exit_price,
                "gross_pnl": r.gross_pnl,
                "charges": r.charges,
                "net_pnl": r.net_pnl,
            }
            for r in rows
        ]

    def get_order_updates(self) -> list[dict[str, Any]]:
        return self.get_order_book()

    def simulate_market_tick(self, seed: int | None = None) -> dict[str, Any]:
        """Advance all simulated quotes and append a new 5m candle, then mark-to-market open positions."""
        rng = random.Random(seed)
        now = datetime.now(timezone.utc)
        instruments = self.db.query(Instrument).filter(Instrument.trading_status == "ACTIVE").all()
        updated = 0

        for inst in instruments:
            last_candle = (
                self.db.query(Candle)
                .filter(Candle.instrument_id == inst.id, Candle.timeframe == "5m")
                .order_by(Candle.timestamp.desc())
                .first()
            )
            prev_close = last_candle.close if last_candle else 100.0
            vol = 0.0022 if inst.segment == "NSE_CASH" else 0.018
            pct_move = rng.gauss(0.0004, vol)
            new_close = max(inst.tick_size * 5, round_to_tick(prev_close * (1.0 + pct_move), inst.tick_size))
            high_p = round_to_tick(max(prev_close, new_close) * (1.0 + abs(rng.gauss(0, vol * 0.45))), inst.tick_size)
            low_p = max(
                inst.tick_size * 2,
                round_to_tick(min(prev_close, new_close) * (1.0 - abs(rng.gauss(0, vol * 0.45))), inst.tick_size),
            )
            next_ts = (
                (last_candle.timestamp.replace(tzinfo=timezone.utc) if last_candle.timestamp.tzinfo is None else last_candle.timestamp)
                + timedelta(minutes=5)
                if last_candle
                else now
            )
            if next_ts <= now:
                next_ts = now.replace(second=0, microsecond=0)
            volume = int((28000 if inst.segment == "NSE_CASH" else 95000) * rng.uniform(0.75, 1.85))
            self.db.add(
                Candle(
                    instrument_id=inst.id,
                    timeframe="5m",
                    timestamp=next_ts,
                    open=prev_close,
                    high=high_p,
                    low=low_p,
                    close=new_close,
                    volume=volume,
                    source="SIMULATED_FEED",
                )
            )
            half_spread = round_to_tick(
                max(inst.tick_size, new_close * (0.0003 if inst.segment == "NSE_CASH" else 0.003)),
                inst.tick_size,
            )
            self.db.add(
                Quote(
                    instrument_id=inst.id,
                    timestamp=now,
                    bid=max(inst.tick_size, round_to_tick(new_close - half_spread, inst.tick_size)),
                    ask=round_to_tick(new_close + half_spread, inst.tick_size),
                    ltp=new_close,
                    volume=volume,
                    source="SIMULATED_FEED",
                )
            )

            # Mark-to-market any open paper position
            pos = self.db.query(Position).filter(Position.symbol == inst.symbol, Position.net_qty != 0).first()
            if pos:
                pos.last_price = new_close
                if pos.side == "BUY":
                    pos.unrealized_pnl = round((new_close - pos.average_price) * pos.net_qty, 2)
                else:
                    pos.unrealized_pnl = round((pos.average_price - new_close) * pos.net_qty, 2)
                pos.updated_at = now
            updated += 1

        # Refresh daily unrealized P&L snapshot, auto-exits, and daily-loss kill switch
        from app.execution.paper import evaluate_open_exits

        open_pos = self.db.query(Position).filter(Position.net_qty != 0).all()
        total_unrealized = round(sum(p.unrealized_pnl for p in open_pos), 2)
        total_exposure = round(sum(p.last_price * abs(p.net_qty) for p in open_pos), 2)
        state = self.db.query(RiskState).order_by(RiskState.id.desc()).first()
        if state:
            state.unrealized_pnl = total_unrealized
            state.exposure = total_exposure
            state.open_positions = len(open_pos)
            state.updated_at = now

        self.db.commit()
        exit_summary = evaluate_open_exits(self.db, now_utc=now)
        return {
            "updated_instruments": updated,
            "timestamp": now.isoformat(),
            "unrealized_pnl": total_unrealized,
            "exits_triggered": exit_summary["exits_triggered"],
            "kill_switch_auto_triggered": exit_summary["kill_switch_auto_triggered"],
        }
