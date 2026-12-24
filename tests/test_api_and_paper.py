import os
import tempfile
import pytest
from fastapi.testclient import TestClient
from app.brokers.live_broker import LiveBrokerAdapter
from app.config import LIVE_TRADING_ENABLED


def test_live_trading_hard_locked():
    assert LIVE_TRADING_ENABLED is False
    broker = LiveBrokerAdapter()
    with pytest.raises(NotImplementedError):
        broker.place_order()
    with pytest.raises(NotImplementedError):
        broker.modify_order()
    with pytest.raises(NotImplementedError):
        broker.cancel_order()


@pytest.fixture
def client(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db_url = f"sqlite:///{path}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app import db as db_mod
    from app import main as main_mod

    engine = create_engine(db_url, connect_args={"check_same_thread": False}, future=True)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "engine", engine)
    monkeypatch.setattr(db_mod, "SessionLocal", TestSession)
    monkeypatch.setattr(main_mod, "SessionLocal", TestSession)

    db_mod.Base.metadata.create_all(bind=engine)
    with TestClient(main_mod.app) as c:
        yield c

    engine.dispose()
    try:
        os.remove(path)
    except OSError:
        pass


def test_end_to_end_paper_lifecycle(client, monkeypatch):
    assert client.get("/health").status_code == 200
    safe = client.get("/config/safety").json()
    assert safe["live_trading_enabled"] is False
    assert safe["mode"] == "PAPER_ONLY"

    uni = client.get("/market/universe").json()
    assert uni["count"] >= 10

    cands = client.get("/market/candidates").json()
    assert cands["count"] >= 10

    # AI proposal evaluation (now includes market_regime and python_calculated_target_price)
    eval_res = client.post("/ai/evaluate", json={"symbol": "RELIANCE", "provider_override": "mock"}).json()
    assert eval_res["accepted"] is True
    assert len(eval_res["input_hash"]) == 64
    assert "regime" in eval_res["market_regime"]

    # Phase 1 endpoints: strategies & long-only option selector
    strat_res = client.get("/strategies/evaluate/RELIANCE")
    assert strat_res.status_code == 200
    assert len(strat_res.json()["results"]) >= 3

    opt_res = client.get("/market/options/select?underlying=NIFTY&spot_price=24510&direction=BULLISH")
    assert opt_res.status_code == 200
    assert opt_res.json()["option_type"] == "CE"

    # Quick paper order with idempotency anchored to live simulated LTP (wide stop so single tick won't auto-exit)
    ref_ltp = eval_res["reference_price"]
    stop_p = round(ref_ltp * 0.90, 2)
    order1 = client.post(
        "/paper/orders/quick",
        json={
            "symbol": "RELIANCE",
            "side": "BUY",
            "strategy": "VWAP_BREAKOUT",
            "reference_price": ref_ltp,
            "stop_price": stop_p,
            "idempotency_key": "TEST-IDEM-001",
        },
    )
    assert order1.status_code == 200
    data1 = order1.json()
    assert data1["live_trading"] is False
    assert data1["status"] == "FILLED"
    assert data1["target_price"] is not None

    # Replaying same idempotency key returns identical order id
    order2 = client.post(
        "/paper/orders/quick",
        json={
            "symbol": "RELIANCE",
            "side": "BUY",
            "strategy": "VWAP_BREAKOUT",
            "reference_price": ref_ltp,
            "stop_price": stop_p,
            "idempotency_key": "TEST-IDEM-001",
        },
    )
    assert order2.status_code == 200
    assert order2.json()["paper_order_id"] == data1["paper_order_id"]

    # Positions check & close (disable wall-clock EOD cutoff for deterministic manual-close test)
    from datetime import time as dt_time
    from app.execution import paper as paper_mod
    monkeypatch.setattr(paper_mod, "EOD_SQUARE_OFF_TIME", dt_time(23, 59))

    positions = client.get("/paper/positions").json()
    assert len(positions) == 1
    pos_id = positions[0]["id"]

    tick = client.post("/market/simulate-tick")
    assert tick.status_code == 200
    assert "exits_triggered" in tick.json()

    exits = client.post("/paper/exits/evaluate")
    assert exits.status_code == 200

    closed = client.post(f"/paper/positions/{pos_id}/close", json={"reason": "TEST_EXIT"})
    assert closed.status_code == 200
    assert closed.json()["live_trading"] is False
    assert closed.json()["exit_reason"] == "TEST_EXIT"

    trades = client.get("/paper/trades").json()
    assert len(trades) == 1

    # Kill switch blocks new paper entries
    ks = client.post("/system/kill-switch", json={"active": True, "reason": "Test block"})
    assert ks.status_code == 200 and ks.json()["kill_switch"] is True
    blocked = client.post(
        "/paper/orders/quick",
        json={"symbol": "INFY", "side": "BUY", "strategy": "VWAP_BREAKOUT"},
    )
    assert blocked.status_code == 400
    assert "kill switch" in blocked.json()["detail"].lower()

    # Reset kill switch and run 5m cycle
    client.post("/system/kill-switch", json={"active": False, "reason": "Test done"})
    cycle = client.post("/scheduler/run-cycle?auto_paper_execute=false")
    assert cycle.status_code == 200

    # Audit & compliance endpoints
    audit = client.get("/audit/decisions").json()
    assert len(audit["ai_decisions"]) >= 1
    assert len(audit["risk_audits"]) >= 1
    assert len(audit["system_events"]) >= 1

    comp = client.get("/compliance/gate").json()
    assert comp["readiness_status"] == "BLOCKED_PAPER_ONLY"
    assert comp["live_trading_enabled"] is False
