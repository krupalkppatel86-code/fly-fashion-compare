"""Pull your data from Garmin Connect into the local store.

Uses the community library `garminconnect` (github.com/cyberjunky/python-garminconnect).
Garmin has no official personal API. In March 2026 Garmin changed its login, which
broke `garth` and every tool built on it; garminconnect 0.3.20+ has its own login
and works again. If login breaks in the future, `pip install -U garminconnect`
is almost always the fix.

Login happens once with email/password (and MFA code if enabled). The OAuth tokens
are saved to ~/.garminconnect and reused, so your password is never stored here.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import config
from .storage import Store

log = logging.getLogger(__name__)


def dig(obj: Any, *path: Any, default: Any = None) -> Any:
    """Safely walk nested dicts/lists: dig(d, "a", 0, "b")."""
    for p in path:
        try:
            obj = obj[p]
        except (KeyError, IndexError, TypeError):
            return default
        if obj is None:
            return default
    return obj


class GarminUnavailable(RuntimeError):
    pass


def connect(
    email: str | None = None,
    password: str | None = None,
    mfa_callback: Callable[[], str] | None = None,
):
    """Return a logged-in Garmin client. Tries saved tokens first."""
    try:
        from garminconnect import Garmin, GarminConnectAuthenticationError
    except ImportError as e:  # pragma: no cover
        raise GarminUnavailable("pip install -r requirements.txt") from e

    config.TOKEN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    # With a tokenstore path, garminconnect tries the saved tokens first, falls back to
    # email/password (+MFA) if they're missing or stale, and saves fresh tokens.
    g = Garmin(email=email or None, password=password or None, prompt_mfa=mfa_callback)
    try:
        g.login(str(config.TOKEN_DIR))
    except GarminConnectAuthenticationError as e:
        if not (email and password):
            raise GarminUnavailable(
                "No working saved Garmin session. Log in once with your Garmin email and password."
            ) from e
        raise GarminUnavailable(f"Garmin rejected the login: {e}") from e
    return g


def start_login(email: str, password: str):
    """Web-UI login. Returns (client, None) when done, or (client, state) when Garmin
    wants an MFA code — then call finish_login(client, state, code)."""
    from garminconnect import Garmin

    config.TOKEN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    g = Garmin(email=email, password=password, return_on_mfa=True)
    status, state = g.login()
    if status == "needs_mfa":
        return g, state
    g.client.dump(str(config.TOKEN_DIR))
    return g, None


def finish_login(g, state, code: str):
    g.resume_login(state, code)
    g.client.dump(str(config.TOKEN_DIR))
    return g


def _activity_row(a: dict[str, Any]) -> dict[str, Any]:
    start = a.get("startTimeLocal") or ""
    return {
        "activity_id": str(a.get("activityId")),
        "day": start[:10],
        "start_local": start,
        "type_key": dig(a, "activityType", "typeKey", default="other"),
        "name": a.get("activityName"),
        "distance_m": a.get("distance"),
        "duration_s": a.get("movingDuration") or a.get("duration"),
        "avg_hr": a.get("averageHR"),
        "max_hr": a.get("maxHR"),
        "elevation_gain_m": a.get("elevationGain"),
        "calories": a.get("calories"),
        "aerobic_te": a.get("aerobicTrainingEffect"),
        "anaerobic_te": a.get("anaerobicTrainingEffect"),
        "vo2max": a.get("vO2MaxValue"),
        "cadence": a.get("averageRunningCadenceInStepsPerMinute"),
        "raw": None,
    }


def _try(label: str, fn: Callable[[], Any]) -> Any:
    """Garmin endpoints fail independently (device doesn't support HRV, etc.).
    One failure must never break the whole sync."""
    try:
        return fn()
    except Exception as e:
        log.warning("Garmin %s failed: %s", label, e)
        return None


def sync(
    g,
    store: Store,
    days: int | None = None,
    progress: Callable[[str], None] = lambda _m: None,
) -> dict[str, int]:
    """Fetch activities + daily health metrics. Incremental after the first run."""
    today = date.today()
    if days is None:
        last = store.last_synced_day()
        # Re-pull the last 3 days: Garmin finalises sleep/HRV after you wake up.
        days = 120 if not last else max(3, (today - date.fromisoformat(last)).days + 3)
    start = today - timedelta(days=days - 1)
    counts = {"activities": 0, "days": 0, "weigh_ins": 0}

    progress(f"Activities since {start}…")
    acts = _try("activities", lambda: g.get_activities_by_date(start.isoformat(), today.isoformat())) or []
    counts["activities"] = store.upsert_activities([_activity_row(a) for a in acts])

    progress("Weigh-ins…")
    body = _try("body composition", lambda: g.get_body_composition(start.isoformat(), today.isoformat()))
    for w in dig(body, "dateWeightList", default=[]) or []:
        grams, d = w.get("weight"), w.get("calendarDate")
        if grams and d:
            store.upsert_daily(d, weight_lb=round(grams / 1000 / config.KG_PER_LB, 1),
                               body_fat_pct=w.get("bodyFat"))
            counts["weigh_ins"] += 1

    for i in range(days):
        d = (start + timedelta(days=i)).isoformat()
        progress(f"Health metrics {d}…")
        s = _try("summary", lambda: g.get_user_summary(d)) or {}
        sl = _try("sleep", lambda: g.get_sleep_data(d)) or {}
        hrv = _try("hrv", lambda: g.get_hrv_data(d)) or {}
        tr = _try("training readiness", lambda: g.get_training_readiness(d))
        mm = _try("max metrics", lambda: g.get_max_metrics(d))
        sleep_s = dig(sl, "dailySleepDTO", "sleepTimeSeconds")
        store.upsert_daily(
            d,
            resting_hr=s.get("restingHeartRate"),
            steps=s.get("totalSteps"),
            stress_avg=s.get("averageStressLevel") if (s.get("averageStressLevel") or -1) >= 0 else None,
            body_battery_high=s.get("bodyBatteryHighestValue"),
            body_battery_low=s.get("bodyBatteryLowestValue"),
            sleep_hours=round(sleep_s / 3600, 2) if sleep_s else None,
            sleep_score=dig(sl, "dailySleepDTO", "sleepScores", "overall", "value"),
            hrv_last_night=dig(hrv, "hrvSummary", "lastNightAvg"),
            hrv_weekly_avg=dig(hrv, "hrvSummary", "weeklyAvg"),
            hrv_status=dig(hrv, "hrvSummary", "status"),
            training_readiness=dig(tr, 0, "score") if isinstance(tr, list) else dig(tr, "score"),
            vo2max=dig(mm, 0, "generic", "vo2MaxPreciseValue") or dig(mm, 0, "generic", "vo2MaxValue"),
        )
        counts["days"] += 1
        time.sleep(0.15)  # be polite; Garmin returns 429 if you go too fast

    now = datetime.now().isoformat(timespec="seconds")
    for key, fn in {
        "race_predictions": lambda: g.get_race_predictions(),
        "training_status": lambda: g.get_training_status(today.isoformat()),
        "lactate_threshold": lambda: g.get_lactate_threshold(),
    }.items():
        val = _try(key, fn)
        if val:
            store.save_snapshot(key, val, now)
    store.set_profile(last_sync=now)
    return counts


def push_weight(g, weight_lb: float, day: str) -> None:
    """Optionally send a check-in weight to Garmin so it shows on your watch/app."""
    g.add_weigh_in(weight=round(weight_lb, 1), unitKey="lbs", timestamp=f"{day}T07:00:00")
