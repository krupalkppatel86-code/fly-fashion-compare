"""Realistic fake data so you can explore the dashboard before connecting Garmin."""

from __future__ import annotations

import random
from datetime import date, timedelta

from . import config
from .storage import Store


# Uses the non-cryptographic `random` module on purpose: this is fake demo data.
def seed(store: Store, days: int = 70, today: date | None = None) -> None:
    rnd = random.Random(42)  # nosec B311
    today = today or date.today()
    store.set_profile(
        name="Demo runner", age=34, sex="male", height_in=68, weight_lb=152.0, goal_weight_lb=142.0,
        weekly_miles=14, long_run_miles=6, runs_per_week=4, first_marathon=True, demo=True,
    )
    acts, w = [], 153.0
    for i in range(days):
        d = today - timedelta(days=days - 1 - i)
        ds = d.isoformat()
        progress = i / days
        if d.weekday() in (1, 3, 6) or (d.weekday() == 4 and rnd.random() < 0.5):
            miles = (7 + 4 * progress if d.weekday() == 6 else 3.5 + 1.5 * progress) * rnd.uniform(0.9, 1.1)
            pace = rnd.uniform(9.9, 10.6) * 60 - 25 * progress - (45 if d.weekday() == 1 else 0)
            acts.append({
                "activity_id": f"demo{i}", "day": ds, "start_local": f"{ds} 06:30:00", "type_key": "running",
                "name": "Morning Run", "distance_m": miles * config.M_PER_MI, "duration_s": miles * pace,
                "avg_hr": rnd.uniform(140, 152) + (10 if d.weekday() == 1 else 0), "max_hr": 172,
                "elevation_gain_m": rnd.uniform(10, 60), "calories": miles * 108, "aerobic_te": rnd.uniform(2.5, 3.8),
                "anaerobic_te": rnd.uniform(0, 1.5), "vo2max": 46, "cadence": rnd.uniform(160, 170), "raw": None,
            })
        elif d.weekday() == 5 and rnd.random() < 0.6:
            acts.append({"activity_id": f"demo{i}s", "day": ds, "start_local": f"{ds} 09:00:00",
                         "type_key": "strength_training", "name": "Strength", "distance_m": 0, "duration_s": 1800,
                         "avg_hr": 110, "max_hr": 140, "elevation_gain_m": 0, "calories": 180, "aerobic_te": 1.5,
                         "anaerobic_te": 1.0, "vo2max": None, "cadence": None, "raw": None})
        w += rnd.gauss(-0.06, 0.45) - (w - (153 - 3.5 * progress)) * 0.3
        store.upsert_daily(
            ds, resting_hr=round(54 - 3 * progress + rnd.gauss(0, 1.5)), steps=rnd.randint(6500, 13000),
            stress_avg=rnd.randint(22, 40), body_battery_high=rnd.randint(60, 95), body_battery_low=rnd.randint(10, 30),
            sleep_hours=round(rnd.uniform(5.8, 8.2), 2), sleep_score=rnd.randint(58, 90),
            hrv_last_night=round(48 + 5 * progress + rnd.gauss(0, 4)), hrv_weekly_avg=round(48 + 5 * progress),
            hrv_status="BALANCED", training_readiness=rnd.randint(45, 88),
            weight_lb=round(w, 1) if rnd.random() < 0.55 else None, vo2max=round(45 + 2 * progress, 1),
        )
        if d.weekday() == 0:
            store.save_checkin(ds, weight_lb=round(w, 1), waist_in=round(34 - progress, 1), sleep_quality=rnd.randint(3, 5),
                               energy=rnd.randint(3, 5), soreness=rnd.randint(1, 3), pain=0,
                               avg_calories=rnd.randint(2250, 2500))
    store.upsert_activities(acts)
    store.save_snapshot("race_predictions", {"time5K": 1500, "time10K": 3140, "timeHalfMarathon": 6960,
                                             "timeMarathon": 14700}, today.isoformat())
