import config
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple


class SessionManager:
    """
    Forex/Gold session clock (UTC).
    Market: opens Sunday ~22:00 UTC, closes Friday ~22:00 UTC.
    """

    def __init__(self):
        # Friday close / Sunday open hour (UTC) — standard FX/gold
        self.weekend_close_hour = int(getattr(config, "MARKET_CLOSE_HOUR_UTC", 22))
        self.weekend_open_hour = int(getattr(config, "MARKET_OPEN_HOUR_UTC", 22))

    def get_current_session(self) -> str:
        now = datetime.now(timezone.utc)
        if not self.is_market_open(now):
            return "CLOSED"

        hour = now.hour
        lon_start = getattr(config, "SESSION_LONDON_START", 7)
        ny_start = getattr(config, "SESSION_NY_START", 12)
        ny_end = getattr(config, "SESSION_NY_END", 16)

        if lon_start <= hour < ny_end:
            if ny_start <= hour < ny_end:
                return "NEW_YORK"  # Overlap -> NY priority
            return "LONDON"
        elif ny_start <= hour < 22:
            return "LATE_NY"
        elif hour >= 22 or hour < lon_start:
            return "ASIAN"

        return "CLOSED"

    def is_market_open(self, now: Optional[datetime] = None) -> bool:
        """True when FX/gold market is open (Sun 22:00 UTC → Fri 22:00 UTC)."""
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)

        wd = now.weekday()  # Mon=0 … Sun=6
        hour = now.hour

        # Saturday always closed
        if wd == 5:
            return False
        # Friday from close hour → closed for weekend
        if wd == 4 and hour >= self.weekend_close_hour:
            return False
        # Sunday before open hour → still closed
        if wd == 6 and hour < self.weekend_open_hour:
            return False
        return True

    def next_market_open_utc(self, now: Optional[datetime] = None) -> datetime:
        """Next market open timestamp (UTC). If already open, returns now."""
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)

        if self.is_market_open(now):
            return now

        wd = now.weekday()
        # Fri after close or Sat → next Sunday open
        if wd == 4 or wd == 5:
            # days until Sunday
            days_to_sun = (6 - wd) % 7
            if days_to_sun == 0:
                days_to_sun = 7
            open_day = (now + timedelta(days=days_to_sun)).replace(
                hour=self.weekend_open_hour, minute=0, second=0, microsecond=0
            )
            # if already Sunday calculation wrong for Fri: Fri=4 → 6-4=2 → Sunday OK
            return open_day

        # Sunday before open
        if wd == 6:
            return now.replace(
                hour=self.weekend_open_hour, minute=0, second=0, microsecond=0
            )

        # Safety: Monday+ shouldn't hit closed except edge cases
        return now

    def seconds_until_market_open(self, now: Optional[datetime] = None) -> int:
        now = now or datetime.now(timezone.utc)
        if self.is_market_open(now):
            return 0
        nxt = self.next_market_open_utc(now)
        return max(0, int((nxt - now.astimezone(timezone.utc)).total_seconds()))

    def market_status(self) -> dict:
        now = datetime.now(timezone.utc)
        open_ = self.is_market_open(now)
        nxt = self.next_market_open_utc(now)
        return {
            "open": open_,
            "session": self.get_current_session(),
            "now_utc": now.strftime("%Y-%m-%d %H:%M UTC"),
            "next_open_utc": nxt.strftime("%Y-%m-%d %H:%M UTC"),
            "seconds_to_open": self.seconds_until_market_open(now),
        }

    def is_kill_zone(self) -> bool:
        if not self.is_market_open():
            return False
        now = datetime.now(timezone.utc)
        hour = now.hour
        minute = now.minute
        time_float = hour + minute / 60.0

        # London Open: 07:00-09:00 UTC
        if 7.0 <= time_float <= 9.0:
            return True
        # NY Open: 13:30-15:30 UTC
        if 13.5 <= time_float <= 15.5:
            return True
        # London Close: 15:00-16:00 UTC
        if 15.0 <= time_float <= 16.0:
            return True

        return False

    def should_trade_now(self, todays_trades_count, is_news_blackout, circuit_breaker) -> dict:
        now = datetime.now(timezone.utc)

        # Market Closed (weekend gap)
        if not self.is_market_open(now):
            sec = self.seconds_until_market_open(now)
            nxt = self.next_market_open_utc(now)
            hrs = sec // 3600
            mins = (sec % 3600) // 60
            return {
                "allowed": False,
                "reason": (
                    f"Market is closed. Opens {nxt.strftime('%a %H:%M')} UTC "
                    f"(in {hrs}h {mins}m). Waiting…"
                ),
                "market_closed": True,
                "seconds_to_open": sec,
            }

        session = self.get_current_session()
        # Asian session
        if session == "ASIAN":
            if getattr(config, "SKIP_ASIAN_SESSION", True):
                return {"allowed": False, "reason": "Asian session skipped (Low Volume)"}

        # Late NY session (after 16:00 UTC to 22:00 UTC) -> Avoid chop
        if session == "LATE_NY":
            if getattr(config, "SKIP_LATE_NY", True):
                return {"allowed": False, "reason": "Late NY session skipped (Low Volume Chop)"}

        if is_news_blackout:
            return {"allowed": False, "reason": "News blackout active"}

        if circuit_breaker:
            return {"allowed": False, "reason": "Circuit breaker active (Consecutive losses)"}

        if todays_trades_count >= getattr(config, "MAX_TRADES_PER_DAY", 15):
            return {"allowed": False, "reason": f"Daily limit reached ({config.MAX_TRADES_PER_DAY} trades)"}

        return {"allowed": True, "reason": ""}
