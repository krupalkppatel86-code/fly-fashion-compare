"""Turn raw Garmin + check-in data into numbers the coach can reason about.

Methods used (all well established, no black boxes):
- Jack Daniels' VDOT formulas for fitness and training paces.
- Riegel's formula (T2 = T1 * (D2/D1)^1.06) as a cross-check for race times.
- Acute:chronic workload ratio (7-day vs 28-day load) for injury risk.
- Exponentially-weighted moving average for a weight trend that ignores
  day-to-day water swings.
- Mifflin-St Jeor for resting energy, plus measured running calories.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean
from typing import Any

from . import config


# ---------------------------------------------------------------- VDOT
def vo2_at_velocity(v_m_min: float) -> float:
    return -4.60 + 0.182258 * v_m_min + 0.000104 * v_m_min ** 2


def pct_max_for_duration(t_min: float) -> float:
    return 0.8 + 0.1894393 * math.exp(-0.012778 * t_min) + 0.2989558 * math.exp(-0.1932605 * t_min)


def vdot_from_race(distance_m: float, seconds: float) -> float:
    t = seconds / 60
    return vo2_at_velocity(distance_m / t) / pct_max_for_duration(t)


def velocity_for_vo2(vo2: float) -> float:
    """Inverse of vo2_at_velocity (positive quadratic root), metres/min."""
    a, b, c = 0.000104, 0.182258, -4.60 - vo2
    return (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)


def race_time_for_vdot(vdot: float, distance_m: float) -> float:
    """Bisection: find T so that vdot_from_race(distance, T) == vdot."""
    lo, hi = distance_m / 600 * 60, distance_m / 50 * 60  # 600 m/min .. 50 m/min
    for _ in range(80):
        mid = (lo + hi) / 2
        if vdot_from_race(distance_m, mid) > vdot:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def sec_per_mile(v_m_min: float) -> float:
    return config.M_PER_MI / v_m_min * 60


def training_paces(vdot: float) -> dict[str, tuple[float, float]]:
    """(fast, slow) seconds-per-mile for each zone."""
    def at(frac: float) -> float:
        return sec_per_mile(velocity_for_vo2(vdot * frac))

    mp = race_time_for_vdot(vdot, config.MARATHON_M) / config.MARATHON_MI
    return {
        "Easy / long": (at(0.74), at(0.62)),
        "Marathon": (mp - 5, mp + 5),
        "Threshold (tempo)": (at(0.88) - 3, at(0.88) + 5),
        "Interval (VO2max)": (at(0.98) - 3, at(0.98) + 3),
        "Strides / reps": (at(1.05) - 5, at(1.05)),
    }


def riegel(seconds: float, d1: float, d2: float, k: float = 1.06) -> float:
    return seconds * (d2 / d1) ** k


# ---------------------------------------------------------------- running load
def runs(activities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [a for a in activities if a.get("type_key") in config.RUN_TYPES and (a.get("distance_m") or 0) > 400]


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def weekly_miles(activities: list[dict[str, Any]], weeks: int = 16, today: date | None = None) -> list[dict[str, Any]]:
    today = today or date.today()
    first = week_start(today) - timedelta(weeks=weeks - 1)
    buckets = {first + timedelta(weeks=i): {"miles": 0.0, "runs": 0, "long": 0.0, "seconds": 0.0}
               for i in range(weeks)}
    for r in runs(activities):
        ws = week_start(date.fromisoformat(r["day"]))
        if ws in buckets:
            m = config.mi(r["distance_m"])
            b = buckets[ws]
            b["miles"] += m
            b["runs"] += 1
            b["long"] = max(b["long"], m)
            b["seconds"] += r.get("duration_s") or 0
    return [{"week": ws, **v} for ws, v in buckets.items()]


def training_load(a: dict[str, Any], max_hr: float, rest_hr: float) -> float:
    """Banister TRIMP if HR is present, otherwise minutes x 1 (rough)."""
    minutes = (a.get("duration_s") or 0) / 60
    hr = a.get("avg_hr")
    if not hr or max_hr <= rest_hr:
        return minutes
    x = max(0.0, min(1.0, (hr - rest_hr) / (max_hr - rest_hr)))
    return minutes * x * 0.64 * math.exp(1.92 * x)


def acwr(activities: list[dict[str, Any]], max_hr: float, rest_hr: float, today: date | None = None) -> dict[str, float]:
    """Acute (7d) : chronic (28d avg week) load. >1.5 is the classic danger zone."""
    today = today or date.today()
    acute = chronic = 0.0
    for a in activities:
        age = (today - date.fromisoformat(a["day"])).days
        if 0 <= age < 28:
            load = training_load(a, max_hr, rest_hr)
            chronic += load
            if age < 7:
                acute += load
    chronic_wk = chronic / 4
    return {"acute": acute, "chronic": chronic_wk, "ratio": (acute / chronic_wk) if chronic_wk > 0 else 0.0}


def estimate_vdot(activities: list[dict[str, Any]], race_predictions: Any = None,
                  today: date | None = None) -> tuple[float | None, str]:
    """Best current fitness estimate.

    1. Garmin's own marathon prediction (uses your HRV/VO2max history), discounted
       slightly because it's optimistic for runners new to the distance.
    2. Otherwise the best effort from the last 6 weeks (runs >= 2 mi), using the
       top-3 VDOT median so one GPS glitch can't inflate it.
    """
    today = today or date.today()
    preds = race_predictions[0] if isinstance(race_predictions, list) and race_predictions else race_predictions
    if isinstance(preds, dict):
        for key, dist in (("timeHalfMarathon", 21097.5), ("time10K", 10000.0), ("timeMarathon", config.MARATHON_M)):
            t = preds.get(key)
            if t:
                return round(vdot_from_race(dist, t) * 0.97, 1), f"Garmin {key[4:]} prediction (-3% safety margin)"
    cutoff = (today - timedelta(days=42)).isoformat()
    vals = sorted(
        (vdot_from_race(r["distance_m"], r["duration_s"]) for r in runs(activities)
         if r["day"] >= cutoff and (r["distance_m"] or 0) >= 3200 and r.get("duration_s")),
        reverse=True,
    )
    if not vals:
        return None, "no recent runs"
    top = vals[:3]
    # Training runs are not races: easy runs sit ~15-20% under race effort.
    # Using the top efforts and a modest uplift keeps paces honest.
    return round(sorted(top)[len(top) // 2] * 1.05, 1), f"best recent runs ({len(vals)} in last 6 weeks)"


# ---------------------------------------------------------------- weight
def weight_series(checkins: list[dict[str, Any]], daily: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Merge check-in weights with Garmin weigh-ins (check-in wins on the same day)."""
    pts = {d["day"]: d["weight_lb"] for d in daily if d.get("weight_lb")}
    pts.update({c["day"]: c["weight_lb"] for c in checkins if c.get("weight_lb")})
    return sorted(pts.items())


def weight_trend(series: list[tuple[str, float]], alpha: float = 0.1) -> list[tuple[str, float, float]]:
    """(day, raw, trend). Trend = EWMA (Hacker's Diet style), robust to water weight."""
    out, t = [], None
    for d, w in series:
        t = w if t is None else t + alpha * (w - t)
        out.append((d, w, round(t, 2)))
    return out


def weekly_rate(trend: list[tuple[str, float, float]], days: int = 21) -> float | None:
    """Pounds per week from a linear fit on the trend over the last `days`."""
    if len(trend) < 4:
        return None
    last = date.fromisoformat(trend[-1][0])
    pts = [(-(last - date.fromisoformat(d)).days, t) for d, _, t in trend
           if (last - date.fromisoformat(d)).days <= days]
    if len(pts) < 3:
        return None
    xs, ys = zip(*pts)
    mx, my = mean(xs), mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return None if den == 0 else round(sum((x - mx) * (y - my) for x, y in pts) / den * 7, 2)


def bmr_mifflin(weight_lb: float, height_in: float, age: int, sex: str) -> float:
    kg, cm = weight_lb * config.KG_PER_LB, height_in * 2.54
    return 10 * kg + 6.25 * cm - 5 * age + (5 if sex.lower().startswith("m") else -161)


@dataclass
class Readiness:
    score: int               # 0..100
    label: str
    reasons: list[str]


def readiness(daily: list[dict[str, Any]], checkins: list[dict[str, Any]], today: date | None = None) -> Readiness:
    """Blend Garmin recovery signals with how you say you feel.
    Garmin's Training Readiness is used directly when available."""
    today = today or date.today()
    recent = [d for d in daily if d["day"] >= (today - timedelta(days=2)).isoformat()]
    base = [d for d in daily if (today - timedelta(days=30)).isoformat() <= d["day"] < (today - timedelta(days=2)).isoformat()]
    reasons, score = [], 70.0

    tr = [d["training_readiness"] for d in recent if d.get("training_readiness")]
    if tr:
        score = tr[-1]
        reasons.append(f"Garmin Training Readiness {int(tr[-1])}")

    def avg(rows, k):
        v = [r[k] for r in rows if r.get(k)]
        return mean(v) if v else None

    rhr_now, rhr_base = avg(recent, "resting_hr"), avg(base, "resting_hr")
    if rhr_now and rhr_base and rhr_now - rhr_base >= 5:
        score -= 10
        reasons.append(f"Resting HR up {rhr_now - rhr_base:.0f} bpm vs your 30-day norm")
    hrv_now, hrv_base = avg(recent, "hrv_last_night"), avg(base, "hrv_last_night")
    if hrv_now and hrv_base and hrv_now < hrv_base * 0.85:
        score -= 10
        reasons.append(f"HRV {hrv_now:.0f} ms is >15% below your baseline {hrv_base:.0f}")
    sl = avg(recent, "sleep_hours")
    if sl and sl < 6:
        score -= 8
        reasons.append(f"Short sleep ({sl:.1f} h)")

    ci = [c for c in checkins if c["day"] >= (today - timedelta(days=3)).isoformat()]
    if ci:
        c = ci[-1]
        if c.get("pain"):
            score = min(score, 30)
            reasons.append("You reported pain" + (f": {c['pain_note']}" if c.get("pain_note") else ""))
        if (c.get("soreness") or 0) >= 4:
            score -= 10
            reasons.append("High muscle soreness")
        if (c.get("energy") or 5) <= 2:
            score -= 8
            reasons.append("Low energy")
    score = max(0, min(100, score))
    label = "Ready to train" if score >= 65 else "Train, but keep it easy" if score >= 45 else "Recovery needed"
    return Readiness(int(score), label, reasons or ["No warning signs"])
