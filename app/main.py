import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy.orm import Session
from app.ai.guardrails import record_ai_decision, validate_ai_output
from app.ai.provider import get_ai_provider
from app.brokers.paper_broker import PaperBrokerAdapter
from app.compliance import get_compliance_status
from app.config import LIVE_TRADING_ENABLED, settings
from app.db import SessionLocal, init_db
from app.execution.paper import close_paper_position, create_paper_order, evaluate_open_exits
from app.market.option_selector import select_option_contracts
from app.market.scanner import build_market_context, scan_candidates, suggest_stop_price, suggest_target_price
from app.strategies.engine import evaluate_all_strategies
from app.market.seed import seed_database
from app.market.session import is_nse_market_open
from app.models import (
    AIDecision,
    Instrument,
    PaperOrder,
    Position,
    RiskAudit,
    SignalRecord,
    Strategy,
    SystemEvent,
    Trade,
)
from app.risk import (
    MAX_CAPITAL_EXPOSURE,
    MAX_DAILY_LOSS,
    MAX_OPEN_POSITIONS,
    RISK_PER_TRADE,
    get_or_create_risk_state,
    persist_risk_audit,
    validate_signal,
)
from app.schemas import (
    AIEvaluateRequest,
    ClosePositionRequest,
    KillSwitchRequest,
    PaperOrderRequest,
    ProposedSignal,
    RiskRequest,
    Segment,
    SignalAction,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="AI Trading Terminal",
    version="0.2.0",
    description="PAPER / SHADOW ONLY. Live execution is hard-locked and disabled.",
    lifespan=lifespan,
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health():
    market_open, market_note = is_nse_market_open()
    return {
        "status": "ok",
        "environment": settings.app_env,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "market_session_open": market_open,
        "market_session_note": market_note,
    }


@app.get("/config/safety")
def safety(db: Session = Depends(get_db)):
    state = get_or_create_risk_state(db, settings.default_paper_capital)
    return {
        "live_trading_enabled": LIVE_TRADING_ENABLED,
        "mode": "PAPER_ONLY",
        "broker_provider": settings.broker_provider,
        "ai_provider": settings.ai_provider,
        "feed_source": "SIMULATED_FEED",
        "options_mode": "LONG_ONLY_PAPER",
        "kill_switch": state.kill_switch,
        "limits": {
            "risk_per_trade_pct": RISK_PER_TRADE * 100,
            "max_daily_loss_pct": MAX_DAILY_LOSS * 100,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "max_capital_exposure_pct": MAX_CAPITAL_EXPOSURE * 100,
        },
    }


@app.get("/market/universe")
def market_universe(
    segment: str | None = Query(default=None),
    allowlisted_only: bool = Query(default=False),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    adapter = PaperBrokerAdapter(db)
    instruments = adapter.get_instruments()
    if segment:
        instruments = [i for i in instruments if i["segment"] == segment.upper()]
    if allowlisted_only:
        instruments = [i for i in instruments if i["is_allowlisted"]]
    if search:
        needle = search.strip().upper()
        instruments = [i for i in instruments if needle in i["symbol"] or (i["underlying"] and needle in i["underlying"])]
    quotes_map = {q["symbol"]: q for q in adapter.get_quotes([i["symbol"] for i in instruments])}
    for inst in instruments:
        q = quotes_map.get(inst["symbol"])
        inst["ltp"] = q["ltp"] if q else None
        inst["bid"] = q["bid"] if q else None
        inst["ask"] = q["ask"] if q else None
        inst["quote_timestamp"] = q["timestamp"] if q else None
    strategies = [
        {
            "id": s.id,
            "name": s.name,
            "version": s.version,
            "segment": s.segment,
            "enabled": s.enabled,
        }
        for s in db.query(Strategy).order_by(Strategy.id).all()
    ]
    return {"count": len(instruments), "instruments": instruments, "strategies": strategies}


@app.get("/market/candidates")
def market_candidates(timeframe: str = Query(default="5m"), db: Session = Depends(get_db)):
    candidates = scan_candidates(db, timeframe=timeframe)
    return {
        "timeframe": timeframe,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "feed_source": "SIMULATED_FEED",
        "count": len(candidates),
        "candidates": candidates,
    }


@app.get("/market/candles/{symbol}")
def market_candles(symbol: str, timeframe: str = Query(default="5m"), db: Session = Depends(get_db)):
    ctx = build_market_context(db, symbol, timeframe=timeframe)
    if not ctx:
        raise HTTPException(status_code=404, detail=f"Instrument {symbol} not found.")
    return ctx


@app.post("/market/simulate-tick")
def simulate_tick(db: Session = Depends(get_db)):
    adapter = PaperBrokerAdapter(db)
    result = adapter.simulate_market_tick()
    return {"status": "TICK_SIMULATED", "feed_source": "SIMULATED_FEED", **result}


@app.get("/market/options/select")
def option_select(
    underlying: str = Query(default="NIFTY"),
    spot_price: float = Query(..., gt=0),
    direction: str = Query(default="BULLISH"),
    max_spread_pct: float = Query(default=1.5, gt=0),
    min_dte_days: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    try:
        return select_option_contracts(
            db=db,
            underlying=underlying,
            spot_price=spot_price,
            direction=direction,
            max_spread_pct=max_spread_pct,
            min_dte_days=min_dte_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/strategies/evaluate/{symbol}")
def strategy_evaluate(symbol: str, timeframe: str = Query(default="5m"), db: Session = Depends(get_db)):
    ctx = build_market_context(db, symbol, timeframe=timeframe)
    if not ctx:
        raise HTTPException(status_code=404, detail=f"Instrument {symbol} not found.")
    results = evaluate_all_strategies(ctx)
    return {
        "symbol": ctx["symbol"],
        "segment": ctx["segment"],
        "market_regime": ctx["market_regime"],
        "results": [r.to_dict() for r in results],
    }


@app.post("/paper/exits/evaluate")
def run_exit_monitor(force_eod_cutoff: bool = Query(default=False), db: Session = Depends(get_db)):
    return evaluate_open_exits(db, force_eod_cutoff=force_eod_cutoff)


@app.post("/ai/evaluate")
def ai_evaluate(req: AIEvaluateRequest, db: Session = Depends(get_db)):
    ctx = build_market_context(db, req.symbol, timeframe=req.timeframe)
    if not ctx:
        raise HTTPException(status_code=404, detail=f"Instrument {req.symbol} not found.")

    provider = get_ai_provider(req.provider_override)
    raw_output = provider.propose_signal_raw(ctx)
    accepted, proposal, rejection_reason = validate_ai_output(raw_output, ctx, db)
    decision = record_ai_decision(
        db=db,
        model_name=provider.model_name,
        market_context=ctx,
        raw_output=raw_output,
        accepted=accepted,
        rejection_reason=rejection_reason,
        proposal=proposal,
    )

    suggested_stop = None
    suggested_target = None
    if accepted and proposal and proposal.action in (SignalAction.BUY, SignalAction.SELL):
        suggested_stop = suggest_stop_price(ctx, proposal.action.value)
        suggested_target = suggest_target_price(ctx, proposal.action.value)

    return {
        "decision_id": decision.id,
        "model": decision.model,
        "prompt_version": decision.prompt_version,
        "input_hash": decision.input_hash,
        "market_regime": ctx["market_regime"],
        "accepted": accepted,
        "rejection_reason": rejection_reason,
        "proposal": proposal.model_dump(mode="json") if proposal else None,
        "raw_output": raw_output,
        "reference_price": ctx["quote"]["ltp"],
        "python_calculated_stop_price": suggested_stop,
        "python_calculated_target_price": suggested_target,
        "mode": "PROPOSAL_ONLY_NOT_EXECUTED",
    }


@app.post("/signals")
def record_signal(signal: ProposedSignal, db: Session = Depends(get_db)):
    if signal.idempotency_key:
        existing = (
            db.query(SignalRecord)
            .filter(SignalRecord.idempotency_key == signal.idempotency_key)
            .first()
        )
        if existing:
            return {"signal_id": existing.id, "status": existing.status, "idempotent_replay": True}

    inst = db.query(Instrument).filter(Instrument.symbol == signal.symbol).first()
    rec = SignalRecord(
        instrument_id=inst.id if inst else None,
        symbol=signal.symbol,
        segment=signal.segment.value,
        action=signal.action.value,
        strategy=signal.strategy,
        timeframe=signal.timeframe,
        rationale=signal.rationale,
        invalidation_condition=signal.invalidation_condition,
        source_time=signal.source_timestamp,
        expiry=signal.expiry,
        confidence=signal.confidence,
        idempotency_key=signal.idempotency_key,
        status="RECORDED_NOT_EXECUTED",
        raw_output=signal.model_dump(mode="json"),
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {"signal_id": rec.id, "status": rec.status, "idempotent_replay": False}


@app.get("/signals")
def list_signals(limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(SignalRecord).order_by(SignalRecord.id.desc()).limit(limit).all()
    return [
        {
            "id": r.id,
            "created_at": r.created_at.isoformat(),
            "symbol": r.symbol,
            "segment": r.segment,
            "action": r.action,
            "strategy": r.strategy,
            "timeframe": r.timeframe,
            "confidence": r.confidence,
            "rationale": r.rationale,
            "invalidation_condition": r.invalidation_condition,
            "status": r.status,
        }
        for r in rows
    ]


@app.post("/risk/validate")
def risk_validate(req: RiskRequest, db: Session = Depends(get_db)):
    state = get_or_create_risk_state(db, settings.default_paper_capital)
    req_with_kill = req.model_copy(
        update={"kill_switch_active": req.kill_switch_active or state.kill_switch}
    )
    daily_pnl = state.realized_pnl + state.unrealized_pnl
    decision = validate_signal(
        req_with_kill,
        daily_pnl=daily_pnl,
        open_positions=state.open_positions,
        current_exposure=state.exposure,
    )
    persist_risk_audit(db, req_with_kill, decision)
    return decision


@app.post("/paper/orders")
def paper_order(req: RiskRequest, db: Session = Depends(get_db)):
    if req.idempotency_key:
        existing = (
            db.query(PaperOrder)
            .filter(PaperOrder.client_order_id == req.idempotency_key)
            .first()
        )
        if existing:
            return {
                "paper_order_id": existing.id,
                "client_order_id": existing.client_order_id,
                "symbol": existing.symbol,
                "side": existing.side,
                "status": existing.status,
                "quantity": existing.quantity,
                "reference_price": existing.reference_price,
                "fill_price": existing.fill_price,
                "stop_price": existing.stop_price,
                "charges": existing.charges,
                "estimated_risk": None,
                "idempotent_replay": True,
                "live_trading": False,
            }

    state = get_or_create_risk_state(db, settings.default_paper_capital)
    req_with_kill = req.model_copy(
        update={"kill_switch_active": req.kill_switch_active or state.kill_switch}
    )
    daily_pnl = state.realized_pnl + state.unrealized_pnl
    decision = validate_signal(
        req_with_kill,
        daily_pnl=daily_pnl,
        open_positions=state.open_positions,
        current_exposure=state.exposure,
    )
    audit = persist_risk_audit(db, req_with_kill, decision)
    if not decision.approved:
        raise HTTPException(status_code=400, detail=decision.reason)
    order = create_paper_order(
        db=db,
        signal=req.signal,
        risk=decision,
        price=req.reference_price,
        client_order_id=req.idempotency_key,
        signal_id=req.signal_id,
        risk_audit_id=audit.id,
    )
    return {
        "paper_order_id": order.id,
        "client_order_id": order.client_order_id,
        "symbol": order.symbol,
        "side": order.side,
        "status": order.status,
        "quantity": order.quantity,
        "reference_price": order.reference_price,
        "fill_price": order.fill_price,
        "stop_price": order.stop_price,
        "target_price": order.target_price,
        "charges": order.charges,
        "estimated_risk": decision.estimated_risk,
        "live_trading": False,
    }


@app.post("/paper/orders/quick")
def paper_order_quick(req: PaperOrderRequest, db: Session = Depends(get_db)):
    """Convenience paper execution endpoint that pulls live simulated market context automatically."""
    ctx = build_market_context(db, req.symbol)
    if not ctx:
        raise HTTPException(status_code=404, detail=f"Instrument {req.symbol} not found.")

    state = get_or_create_risk_state(db, settings.default_paper_capital)
    side = req.side or SignalAction.BUY
    ref_price = req.reference_price or float(ctx["quote"]["ltp"])
    stop_price = req.stop_price or suggest_stop_price(ctx, side.value)
    strat = db.query(Strategy).filter(Strategy.id == req.strategy, Strategy.enabled.is_(True)).first()
    is_allowlisted = bool(ctx["is_allowlisted"] and strat is not None and strat.segment == ctx["segment"])

    signal = ProposedSignal(
        symbol=ctx["symbol"],
        segment=Segment(ctx["segment"]),
        action=side,
        strategy=req.strategy,
        timeframe="5m",
        rationale=req.rationale,
        source_timestamp=datetime.now(timezone.utc),
        expiry=datetime.fromisoformat(ctx["expiry"]) if ctx["expiry"] else None,
        underlying=ctx["underlying"],
        strike=ctx["strike"],
        option_type=ctx["option_type"],
        idempotency_key=req.idempotency_key,
    )
    risk_req = RiskRequest(
        signal=signal,
        reference_price=ref_price,
        stop_price=stop_price,
        available_capital=state.available_capital,
        instrument_lot_size=ctx["lot_size"],
        tick_size=ctx["tick_size"],
        is_allowlisted=is_allowlisted,
        data_is_fresh=ctx["data_is_fresh"],
        market_is_open=ctx["market_is_open"],
        kill_switch_active=state.kill_switch,
        option_type=ctx["option_type"],
        expiry=signal.expiry,
        signal_id=req.signal_id,
        idempotency_key=req.idempotency_key or f"QUICK-{uuid.uuid4().hex[:14].upper()}",
    )
    return paper_order(risk_req, db)


@app.get("/paper/orders")
def paper_orders(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    rows = db.query(PaperOrder).order_by(PaperOrder.id.desc()).limit(limit).all()
    return [
        {
            "id": x.id,
            "created_at": x.created_at.isoformat(),
            "client_order_id": x.client_order_id,
            "broker_order_id": x.broker_order_id,
            "symbol": x.symbol,
            "segment": x.segment,
            "side": x.side,
            "quantity": x.quantity,
            "reference_price": x.reference_price,
            "fill_price": x.fill_price,
            "stop_price": x.stop_price,
            "target_price": x.target_price,
            "charges": x.charges,
            "status": x.status,
            "is_paper": x.is_paper,
        }
        for x in rows
    ]


@app.get("/paper/positions")
def paper_positions(include_closed: bool = Query(default=False), db: Session = Depends(get_db)):
    q = db.query(Position)
    if not include_closed:
        q = q.filter(Position.net_qty != 0)
    rows = q.order_by(Position.updated_at.desc()).all()
    return [
        {
            "id": r.id,
            "symbol": r.symbol,
            "segment": r.segment,
            "side": r.side,
            "net_qty": r.net_qty,
            "average_price": r.average_price,
            "last_price": r.last_price,
            "stop_price": r.stop_price,
            "target_price": r.target_price,
            "unrealized_pnl": r.unrealized_pnl,
            "realized_pnl": r.realized_pnl,
            "updated_at": r.updated_at.isoformat(),
        }
        for r in rows
    ]


@app.post("/paper/positions/{position_id}/close")
def close_position(position_id: int, req: ClosePositionRequest, db: Session = Depends(get_db)):
    try:
        return close_paper_position(db, position_id, exit_price=req.exit_price, reason=req.reason)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/paper/trades")
def paper_trades(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    rows = db.query(Trade).order_by(Trade.id.desc()).limit(limit).all()
    return [
        {
            "id": t.id,
            "closed_at": t.closed_at.isoformat(),
            "symbol": t.symbol,
            "segment": t.segment,
            "side": t.side,
            "quantity": t.quantity,
            "entry_price": t.entry_price,
            "exit_price": t.exit_price,
            "gross_pnl": t.gross_pnl,
            "charges": t.charges,
            "net_pnl": t.net_pnl,
            "exit_reason": t.exit_reason,
        }
        for t in rows
    ]


@app.get("/risk/state")
def risk_state(db: Session = Depends(get_db)):
    state = get_or_create_risk_state(db, settings.default_paper_capital)
    daily_pnl = round(state.realized_pnl + state.unrealized_pnl, 2)
    return {
        "trade_date": state.trade_date,
        "available_capital": state.available_capital,
        "realized_pnl": state.realized_pnl,
        "unrealized_pnl": state.unrealized_pnl,
        "daily_pnl": daily_pnl,
        "daily_loss_limit": round(-state.available_capital * MAX_DAILY_LOSS, 2),
        "risk_per_trade_budget": round(state.available_capital * RISK_PER_TRADE, 2),
        "exposure": state.exposure,
        "max_exposure": round(state.available_capital * MAX_CAPITAL_EXPOSURE, 2),
        "open_positions": state.open_positions,
        "max_open_positions": MAX_OPEN_POSITIONS,
        "kill_switch": state.kill_switch,
        "kill_switch_reason": state.kill_switch_reason,
        "updated_at": state.updated_at.isoformat(),
    }


@app.get("/audit/decisions")
def audit_decisions(limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db)):
    ai_rows = db.query(AIDecision).order_by(AIDecision.id.desc()).limit(limit).all()
    risk_rows = db.query(RiskAudit).order_by(RiskAudit.id.desc()).limit(limit).all()
    event_rows = db.query(SystemEvent).order_by(SystemEvent.id.desc()).limit(limit).all()
    return {
        "ai_decisions": [
            {
                "id": a.id,
                "timestamp": a.timestamp.isoformat(),
                "model": a.model,
                "prompt_version": a.prompt_version,
                "input_hash": a.input_hash,
                "regime": a.regime,
                "symbol": a.symbol,
                "strategy_id": a.strategy_id,
                "action": a.action,
                "accepted": a.accepted,
                "rejection_reason": a.rejection_reason,
                "rationale": a.rationale,
                "output_json": a.output_json,
            }
            for a in ai_rows
        ],
        "risk_audits": [
            {
                "id": r.id,
                "created_at": r.created_at.isoformat(),
                "signal_id": r.signal_id,
                "symbol": r.symbol,
                "approved": r.approved,
                "reason": r.reason,
                "quantity": r.quantity,
                "estimated_risk": r.estimated_risk,
                "risk_budget": r.risk_budget,
                "reference_price": r.reference_price,
                "stop_price": r.stop_price,
                "checks": r.checks_json,
            }
            for r in risk_rows
        ],
        "system_events": [
            {
                "id": e.id,
                "created_at": e.created_at.isoformat(),
                "severity": e.severity,
                "component": e.component,
                "event_type": e.event_type,
                "message": e.message,
                "metadata": e.metadata_json,
            }
            for e in event_rows
        ],
    }


@app.post("/system/kill-switch")
def toggle_kill_switch(req: KillSwitchRequest, db: Session = Depends(get_db)):
    state = get_or_create_risk_state(db, settings.default_paper_capital)
    state.kill_switch = req.active
    state.kill_switch_reason = req.reason if req.active else None
    state.updated_at = datetime.now(timezone.utc)
    db.add(
        SystemEvent(
            severity="CRITICAL" if req.active else "INFO",
            component="risk_control",
            event_type="KILL_SWITCH_ACTIVATED" if req.active else "KILL_SWITCH_RESET",
            message=f"Kill switch {'ACTIVATED' if req.active else 'RESET'}: {req.reason}",
            metadata_json={"active": req.active, "live_trading": LIVE_TRADING_ENABLED},
        )
    )
    db.commit()
    return {
        "kill_switch": state.kill_switch,
        "reason": state.kill_switch_reason,
        "live_trading_enabled": LIVE_TRADING_ENABLED,
    }


@app.get("/compliance/gate")
def compliance_gate():
    return get_compliance_status()


@app.post("/scheduler/run-cycle")
def run_evaluation_cycle(
    auto_paper_execute: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Run one 5-minute cycle: simulate tick -> scan -> AI evaluate top allowlisted candidates -> risk validate."""
    PaperBrokerAdapter(db).simulate_market_tick()
    candidates = scan_candidates(db, timeframe="5m")
    actionable = [c for c in candidates if c["is_allowlisted"] and c["suggested_action"] != "NO_TRADE"][:3]

    cycle_results = []
    for cand in actionable:
        eval_res = ai_evaluate(AIEvaluateRequest(symbol=cand["symbol"], timeframe="5m"), db=db)
        entry = {
            "symbol": cand["symbol"],
            "score": cand["score"],
            "ai_accepted": eval_res["accepted"],
            "ai_action": eval_res["proposal"]["action"] if eval_res["proposal"] else "NO_TRADE",
            "paper_order": None,
            "risk_reason": None,
        }
        if (
            auto_paper_execute
            and eval_res["accepted"]
            and eval_res["proposal"]
            and eval_res["proposal"]["action"] in ("BUY", "SELL")
        ):
            prop = eval_res["proposal"]
            try:
                order = paper_order_quick(
                    PaperOrderRequest(
                        symbol=prop["symbol"],
                        side=SignalAction(prop["action"]),
                        strategy=prop["strategy"],
                        rationale=prop["rationale"],
                        reference_price=eval_res["reference_price"],
                        stop_price=eval_res["python_calculated_stop_price"],
                    ),
                    db=db,
                )
                entry["paper_order"] = order
                entry["risk_reason"] = "APPROVED"
            except HTTPException as exc:
                entry["risk_reason"] = exc.detail
        cycle_results.append(entry)

    db.add(
        SystemEvent(
            severity="INFO",
            component="scheduler",
            event_type="EVAL_CYCLE_COMPLETE",
            message=f"5m cycle evaluated {len(actionable)} candidate(s) (auto_paper_execute={auto_paper_execute}).",
            metadata_json={"candidate_count": len(candidates), "evaluated": len(actionable)},
        )
    )
    db.commit()
    return {
        "cycle_timestamp": datetime.now(timezone.utc).isoformat(),
        "candidates_scanned": len(candidates),
        "candidates_evaluated": len(actionable),
        "results": cycle_results,
        "live_trading": False,
    }
