from datetime import datetime, time, timedelta, timezone
from app.config import settings

IST = timezone(timedelta(hours=5, minutes=30))
NSE_OPEN = time(9, 15)
NSE_CLOSE = time(15, 30)


def is_nse_market_open(now_utc: datetime | None = None, ignore_for_paper: bool | None = None) -> tuple[bool, str]:
    """Return whether NSE cash/F&O regular session is open, plus explanation."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    weekday = now_ist.weekday()
    current_time = now_ist.time()

    real_open = (weekday < 5) and (NSE_OPEN <= current_time <= NSE_CLOSE)
    if real_open:
        return True, f"NSE regular session OPEN ({now_ist.strftime('%H:%M IST')})."

    override = settings.ignore_market_hours_in_paper if ignore_for_paper is None else ignore_for_paper
    if override:
        return True, f"NSE closed ({now_ist.strftime('%a %H:%M IST')}), PAPER simulation override active."
    return False, f"NSE closed ({now_ist.strftime('%a %H:%M IST')})."


def current_ist_trade_date(now_utc: datetime | None = None) -> str:
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST).strftime("%Y-%m-%d")
