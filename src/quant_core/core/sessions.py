"""Minimal U.S. 23/5 equity market session clock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


class MarketSession(StrEnum):
    PREMARKET = "premarket"
    CORE = "core"
    AFTERHOURS = "afterhours"
    OVERNIGHT = "overnight"
    PAUSE = "pause"
    WEEKEND = "weekend"


@dataclass(frozen=True)
class SessionInfo:
    ts_utc: datetime
    ts_et: datetime
    trade_date: date
    session: MarketSession
    is_tradable: bool
    requires_limit_only: bool
    is_extended: bool


def get_session_info(ts_utc: datetime | None = None) -> SessionInfo:
    now_utc = ts_utc or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)
    now_et = now_utc.astimezone(ET)
    wd = now_et.weekday()
    t = now_et.time()

    # Weekend closed: Fri 20:00 ET -> Sun 20:00 ET
    if wd == 5 or (wd == 4 and t >= time(20, 0)) or (wd == 6 and t < time(20, 0)):
        return SessionInfo(now_utc, now_et, now_et.date(), MarketSession.WEEKEND, False, True, True)

    # Daily 20:00-21:00 ET maintenance pause
    if time(20, 0) <= t < time(21, 0):
        return SessionInfo(now_utc, now_et, now_et.date(), MarketSession.PAUSE, False, True, True)

    if time(9, 30) <= t < time(16, 0):
        return SessionInfo(now_utc, now_et, now_et.date(), MarketSession.CORE, True, False, False)
    if time(4, 0) <= t < time(9, 30):
        return SessionInfo(now_utc, now_et, now_et.date(), MarketSession.PREMARKET, True, True, True)
    if time(16, 0) <= t < time(20, 0):
        return SessionInfo(now_utc, now_et, now_et.date(), MarketSession.AFTERHOURS, True, True, True)
    trade_date = now_et.date() + timedelta(days=1) if t >= time(21, 0) else now_et.date()
    return SessionInfo(now_utc, now_et, trade_date, MarketSession.OVERNIGHT, True, True, True)
