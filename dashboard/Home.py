import uuid
import requests
import streamlit as st

st.set_page_config(page_title="AI Trading Terminal (Paper Only)", layout="wide")


def api_get(base: str, path: str, params: dict | None = None):
    r = requests.get(f"{base}{path}", params=params, timeout=5)
    r.raise_for_status()
    return r.json()


def api_post(base: str, path: str, payload: dict | None = None, params: dict | None = None):
    r = requests.post(f"{base}{path}", json=payload, params=params, timeout=10)
    if not r.ok:
        detail = r.text
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            pass
        raise RuntimeError(f"HTTP {r.status_code}: {detail}")
    return r.json()


st.title("AI Trading Terminal — NSE Cash & Long Index Options")
st.error("PAPER / SHADOW MODE ONLY — LIVE TRADING IS DISABLED. Market data is SIMULATED_FEED.")

api = st.sidebar.text_input("Backend URL", "http://127.0.0.1:8000").rstrip("/")
ai_override = st.sidebar.selectbox("AI Evaluator Mode", ["default", "mock", "none"], index=0)

st.sidebar.divider()
st.sidebar.subheader("Simulation Controls")
if st.sidebar.button("Advance 5m Market Tick", use_container_width=True):
    try:
        res = api_post(api, "/market/simulate-tick")
        st.sidebar.success(f"Updated {res['updated_instruments']} instruments (uPnL ₹{res['unrealized_pnl']:.2f})")
    except Exception as e:
        st.sidebar.error(str(e))

auto_paper = st.sidebar.checkbox("Auto-execute approved paper orders in cycle", value=False)
if st.sidebar.button("Run 5m Evaluation Cycle", use_container_width=True):
    try:
        res = api_post(api, "/scheduler/run-cycle", params={"auto_paper_execute": auto_paper})
        st.sidebar.success(
            f"Scanned {res['candidates_scanned']}, evaluated {res['candidates_evaluated']} candidate(s)."
        )
    except Exception as e:
        st.sidebar.error(str(e))

if st.sidebar.button("Refresh Dashboard", use_container_width=True):
    st.rerun()

# Load core telemetry
try:
    safe = api_get(api, "/config/safety")
    health = api_get(api, "/health")
    risk_state = api_get(api, "/risk/state")
except Exception as e:
    st.warning(f"Backend unavailable at {api}: {e}")
    st.info("Start the backend with: `uvicorn app.main:app --reload`")
    st.stop()

# Top KPI bar (two 3-column rows so labels and INR amounts never truncate on narrower screens)
r1c1, r1c2, r1c3 = st.columns(3)
r1c1.metric("Mode", safe["mode"])
r1c2.metric("Live Execution", "DISABLED")
r1c3.metric("Kill Switch", "ACTIVE" if risk_state["kill_switch"] else "OFF")

r2c1, r2c2, r2c3 = st.columns(3)
r2c1.metric("Daily P&L", f"₹{risk_state['daily_pnl']:,.2f}", delta=f"uPnL ₹{risk_state['unrealized_pnl']:,.2f}")
r2c2.metric("Exposure", f"₹{risk_state['exposure']:,.0f}", delta=f"Max ₹{risk_state['max_exposure']:,.0f}")
r2c3.metric("Open Positions", f"{risk_state['open_positions']} / {risk_state['max_open_positions']}")

st.caption(
    f"Session: {health['market_session_note']} | Broker: `{safe['broker_provider']}` | "
    f"AI: `{safe['ai_provider']}` | Options: `{safe['options_mode']}` | Feed: `{safe['feed_source']}`"
)

tabs = st.tabs([
    "Market Scanner",
    "AI Evaluate & Signals",
    "Paper Orders & Positions",
    "Risk Limits & Kill Switch",
    "Audit Trail & Events",
    "Compliance Gate",
])

# 1. MARKET SCANNER
with tabs[0]:
    cand_data = api_get(api, "/market/candidates", params={"timeframe": "5m"})
    candidates = cand_data["candidates"]
    col_f1, col_f2 = st.columns(2)
    seg_filter = col_f1.selectbox("Segment filter", ["ALL", "NSE_CASH", "NSE_INDEX_OPTION"])
    only_allow = col_f2.checkbox("Allowlisted only", value=True)
    filtered = [
        c for c in candidates
        if (seg_filter == "ALL" or c["segment"] == seg_filter)
        and (not only_allow or c["is_allowlisted"])
    ]

    display_rows = [
        {
            "Symbol": c["symbol"],
            "Segment": c["segment"],
            "LTP": c["ltp"],
            "VWAP": c["vwap"],
            "EMA9": c["ema9"],
            "EMA21": c["ema21"],
            "RSI14": c["rsi14"],
            "VolRatio": c["volume_ratio"],
            "Spread%": c["spread_pct"],
            "Regime": c.get("regime", "—"),
            "Score": c["score"],
            "Setup": c["suggested_action"],
            "Strategy": c["suggested_strategy"],
            "PyStop": c["suggested_stop_price"],
            "PyTarget": c.get("suggested_target_price"),
            "Fresh": c["data_is_fresh"],
        }
        for c in filtered
    ]
    st.dataframe(display_rows, use_container_width=True, hide_index=True)

    if filtered:
        sel_sym = st.selectbox("Inspect 5m candles", [c["symbol"] for c in filtered])
        ctx = api_get(api, f"/market/candles/{sel_sym}")
        candles = ctx["candles"]
        if candles:
            chart_data = {
                "timestamp": [c["timestamp"][11:16] for c in candles],
                "close": [c["close"] for c in candles],
            }
            st.line_chart(chart_data, x="timestamp", y="close", height=260)
            ind = ctx["indicators"]
            m1, m2, m3 = st.columns(3)
            m1.metric("LTP", f"₹{ctx['quote']['ltp']:.2f}")
            m2.metric("VWAP", f"₹{ind['vwap']:.2f}" if ind["vwap"] else "—")
            m3.metric("Lot Size", ctx["lot_size"])
            m4, m5, m6 = st.columns(3)
            m4.metric("RSI(14)", f"{ind['rsi14']:.1f}" if ind["rsi14"] is not None else "—")
            m5.metric("ATR(14)", f"{ind['atr14']:.2f}" if ind["atr14"] is not None else "—")
            m6.metric("Regime", (ctx.get("market_regime") or {}).get("regime", "—"))

    with st.expander("Long-Only Index Option Contract Selector"):
        oc1, oc2, oc3 = st.columns(3)
        sel_under = oc1.selectbox("Underlying", ["NIFTY", "BANKNIFTY"], key="opt_under")
        default_spot = 24520.0 if sel_under == "NIFTY" else 52050.0
        sel_spot = oc2.number_input("Spot Price", value=default_spot, step=50.0, key="opt_spot")
        sel_dir = oc3.selectbox("Direction", ["BULLISH", "BEARISH"], key="opt_dir")
        if st.button("Select Ranked Long Option Contracts"):
            try:
                opt_res = api_get(
                    api,
                    "/market/options/select",
                    params={"underlying": sel_under, "spot_price": sel_spot, "direction": sel_dir},
                )
                st.caption(f"Mode: `{opt_res['options_mode']}` | Option type: `{opt_res['option_type']}` (long-only)")
                if opt_res["selected"]:
                    st.dataframe(opt_res["selected"], use_container_width=True, hide_index=True)
                else:
                    st.info("No contracts passed liquidity/DTE filters.")
                if opt_res["rejected"]:
                    st.write("Filtered out:", opt_res["rejected"])
            except Exception as e:
                st.error(str(e))

    with st.expander("Instrument Master & Allowlisted Strategies"):
        uni = api_get(api, "/market/universe")
        st.dataframe(uni["strategies"], use_container_width=True, hide_index=True)
        st.dataframe(uni["instruments"], use_container_width=True, hide_index=True)

# 2. AI EVALUATE & SIGNALS
with tabs[1]:
    st.subheader("Proposal-Only AI Evaluator")
    st.caption(
        "AI may propose action/symbol/strategy/rationale/invalidation only. "
        "Python independently rejects forbidden fields and calculates stop price & quantity."
    )
    uni_syms = [i["symbol"] for i in api_get(api, "/market/universe")["instruments"]]
    ai_sym = st.selectbox("Instrument to evaluate", uni_syms, key="ai_sym")

    if st.button("Run AI Evaluation (Proposal Only)", type="primary"):
        payload = {"symbol": ai_sym, "timeframe": "5m"}
        if ai_override != "default":
            payload["provider_override"] = ai_override
        try:
            res = api_post(api, "/ai/evaluate", payload)
            st.session_state["last_ai_eval"] = res
        except Exception as e:
            st.error(str(e))

    last_eval = st.session_state.get("last_ai_eval")
    if last_eval:
        if last_eval["accepted"]:
            regime_lbl = (last_eval.get("market_regime") or {}).get("regime", "—")
            st.success(
                f"Guardrails PASSED | Regime: `{regime_lbl}` | "
                f"Model: `{last_eval['model']}` | Prompt: `{last_eval['prompt_version']}`"
            )
        else:
            st.error(f"Guardrails REJECTED: {last_eval['rejection_reason']}")
        if last_eval.get("python_calculated_stop_price") is not None:
            st.caption(
                f"Python Stop: ₹{last_eval['python_calculated_stop_price']} | "
                f"Python Target (2R): ₹{last_eval.get('python_calculated_target_price')}"
            )
        st.code(f"Input SHA-256: {last_eval['input_hash']}", language="text")
        st.json(last_eval["proposal"] or last_eval["raw_output"])

        prop = last_eval.get("proposal")
        if last_eval["accepted"] and prop and prop["action"] in ("BUY", "SELL"):
            b1, b2 = st.columns(2)
            if b1.button("Record Signal (Not Executed)"):
                try:
                    sig_payload = {**prop, "idempotency_key": f"SIG-{uuid.uuid4().hex[:12].upper()}"}
                    sig_res = api_post(api, "/signals", sig_payload)
                    st.success(f"Signal recorded: #{sig_res['signal_id']} ({sig_res['status']})")
                except Exception as e:
                    st.error(str(e))
            if b2.button("Risk-Validate & Simulate Paper Order"):
                try:
                    order_res = api_post(
                        api,
                        "/paper/orders/quick",
                        {
                            "symbol": prop["symbol"],
                            "side": prop["action"],
                            "strategy": prop["strategy"],
                            "rationale": prop["rationale"],
                            "reference_price": last_eval["reference_price"],
                            "stop_price": last_eval["python_calculated_stop_price"],
                        },
                    )
                    st.success(
                        f"Paper order #{order_res['paper_order_id']} simulated: "
                        f"{order_res['side']} {order_res['quantity']} {order_res['symbol']} @ ₹{order_res['fill_price']}"
                    )
                except Exception as e:
                    st.error(str(e))

    st.divider()
    st.subheader("Recorded Signals")
    sigs = api_get(api, "/signals", params={"limit": 30})
    if sigs:
        st.dataframe(sigs, use_container_width=True, hide_index=True)
    else:
        st.info("No signals recorded yet.")

# 3. PAPER ORDERS & POSITIONS
with tabs[2]:
    st.subheader("Open Paper Positions")
    ex1, ex2 = st.columns([2, 1])
    force_eod = ex2.checkbox("Simulate 15:15 IST EOD cutoff", value=False)
    if ex1.button("Evaluate Auto-Exits (SL / Target / EOD) & Daily Kill-Switch"):
        try:
            ex_res = api_post(api, "/paper/exits/evaluate", params={"force_eod_cutoff": force_eod})
            st.info(
                f"Exits triggered: {ex_res['exits_triggered']} | "
                f"Auto kill-switch: {ex_res['kill_switch_auto_triggered']} | "
                f"Daily P&L: ₹{ex_res['daily_pnl']:,.2f}"
            )
        except Exception as e:
            st.error(str(e))
    positions = api_get(api, "/paper/positions")
    if positions:
        for p in positions:
            col_a, col_b, col_c, col_d, col_e = st.columns([2.2, 1.2, 1.6, 1.4, 1.2])
            col_a.write(f"**{p['symbol']}** ({p['segment']})")
            col_b.write(f"{p['side']} {p['net_qty']}")
            col_c.write(f"Avg ₹{p['average_price']:.2f} | SL ₹{p['stop_price']} | TGT ₹{p.get('target_price')}")
            col_d.write(f"uPnL: ₹{p['unrealized_pnl']:,.2f}")
            if col_e.button("Square Off", key=f"close_{p['id']}"):
                try:
                    closed = api_post(api, f"/paper/positions/{p['id']}/close", {"reason": "DASHBOARD_CLOSE"})
                    st.success(f"Closed {closed['symbol']} net P&L: ₹{closed['net_pnl']:,.2f}")
                    st.rerun()
                except Exception as e:
                    st.error(str(e))
    else:
        st.info("No open paper positions.")

    st.divider()
    st.subheader("Paper Order Blotter")
    orders = api_get(api, "/paper/orders", params={"limit": 50})
    if orders:
        st.dataframe(orders, use_container_width=True, hide_index=True)
    else:
        st.info("No paper orders simulated yet.")

    st.divider()
    st.subheader("Closed Trades Ledger")
    trades = api_get(api, "/paper/trades", params={"limit": 50})
    if trades:
        st.dataframe(trades, use_container_width=True, hide_index=True)
    else:
        st.info("No closed trades yet.")

# 4. RISK LIMITS & KILL SWITCH
with tabs[3]:
    st.subheader("Deterministic Risk Controls")
    exp_ratio = min(1.0, risk_state["exposure"] / max(risk_state["max_exposure"], 1.0))
    st.write(f"Capital Exposure: ₹{risk_state['exposure']:,.2f} / ₹{risk_state['max_exposure']:,.2f}")
    st.progress(exp_ratio)

    pos_ratio = min(1.0, risk_state["open_positions"] / max(risk_state["max_open_positions"], 1))
    st.write(f"Open Positions: {risk_state['open_positions']} / {risk_state['max_open_positions']}")
    st.progress(pos_ratio)

    loss_used = max(0.0, -risk_state["daily_pnl"])
    loss_cap = abs(risk_state["daily_loss_limit"])
    st.write(f"Daily Loss Buffer Used: ₹{loss_used:,.2f} / ₹{loss_cap:,.2f}")
    st.progress(min(1.0, loss_used / max(loss_cap, 1.0)))

    st.info(
        f"Risk per trade budget: ₹{risk_state['risk_per_trade_budget']:,.2f} "
        f"({safe['limits']['risk_per_trade_pct']}% of ₹{risk_state['available_capital']:,.0f})"
    )

    st.divider()
    st.subheader("Kill Switch")
    if risk_state["kill_switch"]:
        st.error(f"KILL SWITCH ACTIVE: {risk_state['kill_switch_reason']}")
    else:
        st.success("Kill switch is OFF (paper entries permitted if all risk checks pass).")

    ks_reason = st.text_input("Reason for kill switch action", value="Manual operator safety control")
    k1, k2 = st.columns(2)
    if k1.button("ACTIVATE KILL SWITCH", type="primary"):
        api_post(api, "/system/kill-switch", {"active": True, "reason": ks_reason})
        st.rerun()
    if k2.button("Reset Kill Switch"):
        api_post(api, "/system/kill-switch", {"active": False, "reason": ks_reason})
        st.rerun()

# 5. AUDIT TRAIL & EVENTS
with tabs[4]:
    audit = api_get(api, "/audit/decisions", params={"limit": 40})
    a_tab1, a_tab2, a_tab3 = st.tabs(["AI Decisions", "Risk Audits", "System Events (Append-Only)"])
    with a_tab1:
        st.dataframe(
            [
                {
                    "ID": a["id"],
                    "Time": a["timestamp"],
                    "Symbol": a["symbol"],
                    "Regime": a.get("regime", "—"),
                    "Action": a["action"],
                    "Accepted": a["accepted"],
                    "Model": a["model"],
                    "Rejection": a["rejection_reason"],
                    "InputHash": a["input_hash"][:12] + "...",
                    "Rationale": a["rationale"],
                }
                for a in audit["ai_decisions"]
            ],
            use_container_width=True,
            hide_index=True,
        )
    with a_tab2:
        st.dataframe(
            [
                {
                    "ID": r["id"],
                    "Time": r["created_at"],
                    "Symbol": r["symbol"],
                    "Approved": r["approved"],
                    "Qty": r["quantity"],
                    "EstRisk": r["estimated_risk"],
                    "Budget": r["risk_budget"],
                    "Reason": r["reason"],
                }
                for r in audit["risk_audits"]
            ],
            use_container_width=True,
            hide_index=True,
        )
    with a_tab3:
        st.dataframe(
            [
                {
                    "ID": e["id"],
                    "Time": e["created_at"],
                    "Severity": e["severity"],
                    "Component": e["component"],
                    "Type": e["event_type"],
                    "Message": e["message"],
                }
                for e in audit["system_events"]
            ],
            use_container_width=True,
            hide_index=True,
        )

# 6. COMPLIANCE GATE
with tabs[5]:
    comp = api_get(api, "/compliance/gate")
    st.warning(f"Live Readiness: **{comp['readiness_status']}** — {comp['disclaimer']}")
    for row in comp["items"]:
        badge = "🔒 ENFORCED" if row["status"] == "ENFORCED" else "⏳ PENDING"
        st.markdown(f"**{row['id']}.** {badge} — {row['item']}")
    st.write("Official references:", comp["official_links"])
