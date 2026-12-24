from app.config import LIVE_TRADING_ENABLED

COMPLIANCE_GATE_ITEMS = [
    {"id": 1, "item": "Select broker and obtain written confirmation for this exact AI-assisted architecture.", "status": "PENDING"},
    {"id": 2, "item": "Establish retail self-developed algo vs third-party algo-provider classification.", "status": "PENDING"},
    {"id": 3, "item": "Verify current SEBI circulars, exchange implementation standards, and broker rules.", "status": "PENDING"},
    {"id": 4, "item": "Confirm order tagging, order-rate counting, registration/ID thresholds, permitted order types, and authentication.", "status": "PENDING"},
    {"id": 5, "item": "Confirm static-IP and hosting requirements for the selected client/provider route.", "status": "PENDING"},
    {"id": 6, "item": "Confirm whether AI-generated discretionary signals change broker/exchange classification or approval route.", "status": "PENDING"},
    {"id": 7, "item": "Confirm cash equity and index-option product permissions, RMS, and margin requirements.", "status": "PENDING"},
    {"id": 8, "item": "Complete security, audit-retention, failure-recovery, and operational-resilience reviews.", "status": "PENDING"},
    {"id": 9, "item": "Complete historical, out-of-sample, paper, and shadow tests.", "status": "PENDING"},
    {"id": 10, "item": "Keep live execution disabled until all applicable requirements are signed off.", "status": "ENFORCED"},
]


def get_compliance_status() -> dict:
    return {
        "live_trading_enabled": LIVE_TRADING_ENABLED,
        "readiness_status": "BLOCKED_PAPER_ONLY",
        "disclaimer": "This checklist is not legal advice. Live trading is hard-coded off in app/config.py.",
        "official_links": {
            "SEBI": "https://www.sebi.gov.in/",
            "NSE": "https://www.nseindia.com/",
        },
        "items": COMPLIANCE_GATE_ITEMS,
    }
