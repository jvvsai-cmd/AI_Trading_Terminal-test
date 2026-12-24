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


def test_end_to_end_paper_lifecycle(client):
    assert client.get("/health").status_code == 200
    safe = client.get("/config/safety").json()
    assert safe["live_trading_enabled"] is False
    assert safe["mode"] == "PAPER_ONLY"

    uni = client.get("/market/universe").json()
    assert uni["count"] >= 10

    cands = client.get("/market/candidates").json()
    assert cands["count"] >= 10

    # AI proposal evaluation
    eval_res = client.post("/ai/evaluate", json={"symbol": "RELIANCE", "provider_override": "mock"}).json()
    assert eval_res["accepted"] is True
    assert len(eval_res["input_hash"]) == 64

    # Quick paper order with idempotency
    order1 = client.post(
        "/paper/orders/quick",
        json={
            "symbol": "RELIANCE",
            "side": "BUY",
            "strategy": "VWAP_BREAKOUT",
            "reference_price": 2900.0,
            "stop_price": 2860.0,
            "idempotency_key": "TEST-IDEM-001",
        },
    )
    assert order1.status_code == 200
    data1 = order1.json()
    assert data1["live_trading"] is False

    # Replaying same idempotency key returns identical order id
    order2 = client.post(
        "/paper/orders/quick",
        json={
            "symbol": "RELIANCE",
            "side": "BUY",
            "strategy": "VWAP_BREAKOUT",
            "reference_price": 2900.0,
            "stop_price": 2860.0,
            "idempotency_key": "TEST-IDEM-001",
        },
    )
    assert order2.status_code == 200
    assert order2.json()["paper_order_id"] == data1["paper_order_id"]

    # Positions check & close
    positions = client.get("/paper/positions").json()
    assert len(positions) == 1
    pos_id = positions[0]["id"]

    tick = client.post("/market/simulate-tick")
    assert tick.status_code == 200

    closed = client.post(f"/paper/positions/{pos_id}/close", json={"reason": "TEST_EXIT"})
    assert closed.status_code == 200
    assert closed.json()["live_trading"] is False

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
