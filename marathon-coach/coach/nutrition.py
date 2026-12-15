"""Weight-loss plan that doesn't sabotage half-marathon training.

Principles (from sports-nutrition consensus, e.g. IOC / ACSM statements on
energy availability and RED-S):
- Lose slowly: ~0.5-0.75 lb/week, never more than ~1% of body weight/week.
- Deficit lives on rest/easy days. Long-run and hard days are fueled fully.
- Ease off the deficit in peak weeks; eat at maintenance during taper/race week.
- High protein (1.8-2.0 g/kg) to keep muscle while losing fat.
- It self-calibrates: if your trend weight isn't moving as predicted, the
  daily target shifts. If you log average intake, it computes your real TDEE.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from . import analytics as an
from . import config

KCAL_PER_LB_FAT = 3500


@dataclass
class NutritionPlan:
    trend_weight: float | None
    goal_weight: float | None
    target_rate: float              # lb/week (positive = loss)
    actual_rate: float | None       # lb/week (positive = loss)
    projected_race_weight: float | None
    maintenance_kcal: int
    targets: dict[str, dict[str, int]]   # day type -> kcal/protein/carbs/fat
    messages: list[str]


def _phase_rate(phase: str, weight: float) -> float:
    cap = weight * 0.0075
    return {"Base": min(0.75, cap), "Build": min(0.6, cap), "Peak": min(0.35, cap)}.get(phase, 0.0)


def build_nutrition(profile: dict[str, Any], checkins: list[dict[str, Any]], daily: list[dict[str, Any]],
                    activities: list[dict[str, Any]], phase: str, today: date | None = None,
                    long_miles: float = 12.0) -> NutritionPlan:
    today = today or date.today()
    series = an.weight_series(checkins, daily)
    trend = an.weight_trend(series)
    tw = trend[-1][2] if trend else profile.get("weight_lb")
    slope = an.weekly_rate(trend)
    actual_rate = -slope if slope is not None else None
    goal = profile.get("goal_weight_lb")
    msgs: list[str] = []
    weight = float(tw or 150)

    # ---- energy needs
    height = float(profile.get("height_in") or 68)
    age = int(profile.get("age") or 35)
    sex = profile.get("sex") or "male"
    bmr = an.bmr_mifflin(weight, height, age, sex)
    recent_steps = [d["steps"] for d in daily[-14:] if d.get("steps")]
    steps = sum(recent_steps) / len(recent_steps) if recent_steps else 7000
    # Steps include running; strip ~1400 steps/mi of recent running to get lifestyle activity.
    wk = an.weekly_miles(activities, weeks=3, today=today)
    run_mi_day = sum(w["miles"] for w in wk[:-1]) / 14 if len(wk) > 1 else 0
    life_steps = max(2000, steps - run_mi_day * 1400)
    factor = 1.2 + min(0.3, life_steps / 10000 * 0.2)
    maintenance_rest = bmr * factor
    kcal_per_mile = 0.72 * weight  # gross cost of running ~0.7-0.75 kcal/lb/mile

    target_rate = _phase_rate(phase, weight)
    if goal and weight <= goal:
        target_rate = 0.0
        msgs.append(f"You're at/below your goal of {goal:g} lb — eating for maintenance and performance now.")

    # ---- self-calibration
    logged = [c["avg_calories"] for c in checkins[-21:] if c.get("avg_calories")]
    calib = 0.0
    if logged and actual_rate is not None and len(trend) >= 10:
        intake = sum(logged) / len(logged)
        real_tdee = intake + actual_rate * KCAL_PER_LB_FAT / 7
        model_tdee = maintenance_rest + run_mi_day * kcal_per_mile
        calib = max(-400, min(400, real_tdee - model_tdee))
        msgs.append(f"From your logged intake (~{intake:.0f} kcal/day) and trend, your real burn is ≈{real_tdee:.0f} kcal/day; "
                    f"targets adjusted by {calib:+.0f}.")
    elif actual_rate is not None and len(trend) >= 10 and target_rate > 0:
        gap = target_rate - actual_rate
        if gap > 0.3:
            calib = -150
            msgs.append(f"Trend loss is {actual_rate:.2f} lb/wk vs target {target_rate:.2f}: trimming ~150 kcal/day (mostly from rest days).")
        elif actual_rate > weight * 0.01:
            calib = +250
            msgs.append(f"Losing {actual_rate:.2f} lb/wk — too fast for race training (muscle loss, injury, RED-S risk). Adding ~250 kcal/day.")
        else:
            msgs.append(f"Losing {actual_rate:.2f} lb/wk on trend — right on target. No change.")
    maintenance_rest += calib

    deficit = target_rate * KCAL_PER_LB_FAT / 7
    kg_w = weight * config.KG_PER_LB
    protein = round(kg_w * (2.0 if target_rate > 0 else 1.7))

    def day(miles: float, carbs_gkg: float, deficit_share: float) -> dict[str, int]:
        kcal = maintenance_rest + miles * kcal_per_mile - deficit * deficit_share
        kcal = max(kcal, bmr * 1.1)  # floor: never below resting needs
        fat = max(kg_w * 0.8, kcal * 0.25 / 9)
        carbs = max(kg_w * carbs_gkg, (kcal - protein * 4 - fat * 9) / 4)
        kcal = protein * 4 + carbs * 4 + fat * 9
        return {"kcal": int(round(kcal, -1)), "protein_g": protein, "carbs_g": int(round(carbs)), "fat_g": int(round(fat))}

    # Deficit shares average ~1.0 across a typical week (3 rest/easy-heavy days carry more).
    targets = {
        "Rest / strength day": day(0, 3.0, 1.4),
        "Easy run (4-6 mi)": day(5, 4.5, 1.1),
        "Workout day": day(6, 5.5, 0.7),
        f"Long run day ({long_miles:g} mi)": day(long_miles, 7.0 if long_miles >= 12 else 6.0, 0.0),
    }

    # ---- projection
    weeks_left = max(0, (config.RACE_DATE - today).days / 7)
    projected = None
    if tw:
        loss_weeks = max(0.0, weeks_left - 3)  # no deficit in the final 3 weeks
        rate = min(target_rate, actual_rate if actual_rate and actual_rate > 0 else target_rate)
        projected = round(max(goal or 0, weight - rate * loss_weeks), 1)
        if goal and projected > goal + 0.5:
            msgs.append(f"At a safe pace you'll reach ≈{projected:g} lb by race day; {goal:g} lb is realistic as a post-race goal. "
                        "Every ~1 lb lost is worth roughly 1-2 s/mile on race pace.")
    msgs.append("Never diet on long-run day, and eat 30-60 g carbs/hour during runs over 75 min.")
    if phase in ("Taper", "Race"):
        msgs.append("Taper/race week: maintenance calories. Carb-load 8-10 g/kg for the 2-3 days before the race.")
    return NutritionPlan(tw, goal, round(target_rate, 2), actual_rate, projected, int(maintenance_rest), targets, msgs)
