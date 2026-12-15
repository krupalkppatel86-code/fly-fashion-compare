"""Constants and paths shared across the app."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

RACE_NAME = "Jersey City Half Marathon"
RACE_DATE = date(2027, 4, 18)  # Sunday, 7:00 AM start at Newport
RACE_M = 21097.5          # half marathon
RACE_MI = 13.1094
RACE_LABEL_MI = 13.1
FULL_MARATHON_M = 42195.0  # only used to read Garmin's race predictions

M_PER_MI = 1609.344
KG_PER_LB = 0.45359237

DATA_DIR = Path(os.getenv("COACH_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "coach.db"
# garminconnect stores its OAuth tokens here so you only type your password once.
TOKEN_DIR = Path(os.getenv("GARMINTOKENS", Path.home() / ".garminconnect"))

RUN_TYPES = {
    "running",
    "treadmill_running",
    "trail_running",
    "track_running",
    "indoor_running",
    "virtual_run",
    "street_running",
}


def mi(meters: float | None) -> float:
    return (meters or 0.0) / M_PER_MI


def lb(kg: float | None) -> float | None:
    return None if kg is None else kg / KG_PER_LB


def kg(pounds: float | None) -> float | None:
    return None if pounds is None else pounds * KG_PER_LB


def fmt_pace(sec_per_mile: float | None) -> str:
    if not sec_per_mile or sec_per_mile <= 0:
        return "–"
    s = int(round(sec_per_mile))
    return f"{s // 60}:{s % 60:02d}/mi"


def fmt_time(seconds: float | None) -> str:
    if not seconds:
        return "–"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
