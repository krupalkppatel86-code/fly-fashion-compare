"""Adaptive marathon + strength plan, rebuilt from your real data every time.

How it adapts
-------------
The plan is never a fixed PDF. Each time it is generated it:
1. Re-baselines from what you actually ran in the last 4 weeks (from Garmin),
   so missed weeks restart progression from reality instead of the paper plan.
2. Compares last week's actual miles with what was prescribed (frozen in
   plan_history) and holds or eases progression if you fell short.
3. Checks load spikes (acute:chronic ratio) and pulls back if >1.3 / >1.5.
4. Uses readiness (Garmin Training Readiness, HRV, resting HR, sleep, and
   your check-in soreness/energy/pain) to swap hard days for easy ones.
5. Sets training paces from your current fitness (VDOT), re-estimated weekly.

Every change comes with a plain-English reason in `adjustments`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from . import analytics as an
from . import config


@dataclass
class Session:
    day: str            # ISO date
    weekday: str
    kind: str           # rest | easy | quality | long | race | strength | cross
    title: str
    miles: float = 0.0
    detail: str = ""
    strength: str = ""  # strength prescription on the same day, if any


@dataclass
class Week:
    index: int
    start: str
    phase: str
    miles: float
    long_run: float
    sessions: list[Session] = field(default_factory=list)
    focus: str = ""


@dataclass
class Plan:
    generated: str
    vdot: float | None
    vdot_source: str
    predicted_marathon_s: float | None
    paces: dict[str, tuple[float, float]]
    baseline_miles: float
    peak_miles: float
    weeks: list[Week]
    adjustments: list[str]
    readiness: an.Readiness

    def current_week(self) -> Week:
        return self.weeks[0]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# weekday index -> role.  Long run on Sunday because race day is a Sunday.
LAYOUTS = {
    3: {1: "Q", 3: "E", 6: "L"},
    4: {1: "Q", 3: "E", 4: "E", 6: "L"},
    5: {1: "Q", 2: "E", 3: "Q2", 4: "E", 6: "L"},
    6: {0: "E", 1: "Q", 2: "E", 3: "Q2", 4: "E", 6: "L"},
}
STRENGTH_DAYS = {3: [0, 4], 4: [0, 3], 5: [0, 3], 6: [2, 5]}

STRENGTH = {
    "Base": ("Strength A — build the chassis (35 min)",
             "3x10-12: goblet squat, Romanian deadlift, reverse lunge, glute bridge, "
             "calf raise (straight + bent knee, 3x15), side plank 3x30s/side, dead bug 3x10."),
    "Build": ("Strength B — heavier, fewer reps (35 min)",
              "3x6-8 heavy: split squat, single-leg RDL, step-ups, hip thrust; calf raise 3x12 loaded; "
              "Copenhagen plank 3x20s; pallof press 3x10. Keep 2 reps in reserve."),
    "Peak": ("Strength — maintain (25 min)",
             "2x6 moderate: split squat, single-leg RDL, hip thrust, calf raise; side plank 2x30s. "
             "Never the day before a long run or workout."),
    "Taper": ("Mobility + light activation (15 min)",
              "Bodyweight: glute bridge, clamshell, calf raise 2x15, hip flexor + calf stretching."),
    "Race": ("Mobility only (10 min)", "Leg swings, ankle circles, easy stretching. No new soreness this week."),
}


# ------------------------------------------------------------------ helpers
def _rng(paces: dict[str, tuple[float, float]], key: str) -> str:
    a, b = paces[key]
    return f"{config.fmt_pace(a)[:-3]}–{config.fmt_pace(b)}"


def _round_half(x: float) -> float:
    return round(x * 2) / 2


def race_week_start() -> date:
    return an.week_start(config.RACE_DATE)


def _phase(i: int, n: int) -> str:
    if i == n - 1:
        return "Race"
    if i >= n - 3:
        return "Taper"
    build_weeks = n - 3
    if i >= build_weeks - 4:
        return "Peak"
    if i < max(2, build_weeks // 3):
        return "Base"
    return "Build"


def _volume_curve(start_miles: float, start_long: float, n: int, profile: dict[str, Any]) -> list[tuple[float, float]]:
    """(weekly miles, long run) per week from now to race week."""
    first_marathon = profile.get("first_marathon", True)
    cap = float(profile.get("max_weekly_miles") or (42 if first_marathon else 55))
    long_cap = 20.0
    out: list[tuple[float, float]] = []
    m, L = max(start_miles, 8.0), max(start_long, 4.0)
    build_weeks = n - 3
    peak_long_idx = build_weeks - 1  # biggest long run 3 weeks before the race
    for i in range(n):
        ph = _phase(i, n)
        if ph in ("Taper", "Race"):
            continue
        cutback = (i + 1) % 4 == 0 and i < peak_long_idx
        if i > 0 and not cutback:
            m = min(cap, max(m * 1.10, m + 1.5))
            # long run climbs by up to 2 mi/week, aiming for 20 at peak_long_idx
            weeks_left = max(1, sum(1 for j in range(i, peak_long_idx + 1) if (j + 1) % 4 != 0))
            step = min(2.0, max(1.0, (long_cap - L) / weeks_left))
            L = min(long_cap, L + step)
        wk_m, wk_L = (m * 0.8, L * 0.7) if cutback else (m, L)
        # Don't stack 20-milers back to back: alternate with a ~15 mi long run.
        # (Counted back from the peak so the last 20-miler lands 3 weeks before race day.)
        if not cutback and wk_L >= long_cap - 0.5 and (peak_long_idx - i) % 2 == 1:
            wk_L = 15.0
        wk_m = max(wk_m, wk_L / 0.55)  # long run shouldn't dwarf the rest of the week
        out.append((wk_m, wk_L))
    peak_m = max((x[0] for x in out), default=m)
    peak_L = max((x[1] for x in out), default=L)
    taper = [(peak_m * 0.75, min(13.0, peak_L * 0.65)), (peak_m * 0.55, min(10.0, peak_L * 0.5))]
    taper_weeks = sum(1 for i in range(n) if _phase(i, n) == "Taper")
    out += taper[2 - taper_weeks:]
    out.append((peak_m * 0.35 + config.MARATHON_MI, config.MARATHON_MI))
    out = [(_round_half(a), _round_half(b)) for a, b in out[:n]]
    out[-1] = (out[-1][0], 26.2)
    return out


def _quality(phase: str, slot: str, miles: float, paces: dict[str, tuple[float, float]], wk_i: int) -> tuple[str, str]:
    p = {k: _rng(paces, k) for k in paces} if paces else {}
    E, M, T, I, R = (p.get(k, "by feel") for k in
                     ("Easy / long", "Marathon", "Threshold (tempo)", "Interval (VO2max)", "Strides / reps"))
    if slot == "Q2":
        if phase == "Base":
            return "Easy + hills", f"{miles:g} mi easy ({E}) incl. 6x45s uphill at strong effort, jog down."
        mp = min(10.0, max(3.0, round(miles * 0.6)))
        return "Marathon-pace run", f"{miles:g} mi: 1-2 mi easy, {mp:g} mi at marathon pace ({M}), rest easy."
    if phase == "Base":
        return "Easy + strides", f"{miles:g} mi easy ({E}) then 6x20s strides ({R}) with full recovery."
    if phase == "Build":
        t = min(5.0, max(2.0, round(miles * 0.45)))
        if wk_i % 2:
            return "Cruise intervals", f"{miles:g} mi: warm up, {int(t)}x1 mi at threshold ({T}) w/ 1 min jog, cool down."
        return "Tempo run", f"{miles:g} mi: 1.5 mi easy, {t:g} mi continuous at threshold ({T}), cool down."
    if phase == "Peak":
        reps = 5 if miles < 7 else 6
        return "VO2max intervals", f"{miles:g} mi: warm up 2 mi, {reps}x1000m at interval pace ({I}), 2-3 min jog, cool down."
    if phase == "Taper":
        return "Sharpening", f"{miles:g} mi: 2 mi easy, 3x1 mi at marathon pace ({M}) w/ 2 min jog, 4 strides."
    return "Shakeout + strides", f"{miles:g} mi very easy, 4x20s strides. Feel fresh, not fit."


def _long(phase: str, miles: float, paces: dict[str, tuple[float, float]], wk_i: int, first: bool) -> tuple[str, str]:
    E = _rng(paces, "Easy / long") if paces else "conversational pace"
    M = config.fmt_pace(paces["Marathon"][0]) if paces else "goal pace"
    fuel = " Practise fueling: 30-60 g carbs/hour from minute 45 (gels you'll use on race day)." if miles >= 10 else ""
    if phase in ("Build", "Peak") and miles >= 12 and (wk_i % 2 == 0 or not first):
        mp = 2 if first else min(6, round(miles / 3))
        return "Long run, fast finish", f"{miles:g} mi at {E}; last {mp} mi at marathon pace ({M}).{fuel}"
    return "Long run", f"{miles:g} mi easy at {E} (slower is fine — time on feet is the point).{fuel}"


# ------------------------------------------------------------------ main entry
def build_plan(
    profile: dict[str, Any],
    activities: list[dict[str, Any]],
    daily: list[dict[str, Any]],
    checkins: list[dict[str, Any]],
    plan_history: list[dict[str, Any]] | None = None,
    race_predictions: Any = None,
    today: date | None = None,
) -> Plan:
    today = today or date.today()
    this_week = an.week_start(today)
    weeks_list: list[date] = []
    d = this_week
    while d <= race_week_start():
        weeks_list.append(d)
        d += timedelta(weeks=1)
    n = len(weeks_list)
    if n == 0:
        raise ValueError("Race day has passed — update RACE_DATE in coach/config.py.")
    adjustments: list[str] = []

    # 1. Baseline from reality ------------------------------------------------
    wk = an.weekly_miles(activities, weeks=5, today=today)
    completed = wk[:-1]  # exclude the current, unfinished week
    actual = [w["miles"] for w in completed]
    have_data = any(m > 0 for m in actual)
    if have_data:
        baseline = sum(actual) / len(actual)
        long_base = max(w["long"] for w in completed)
        adjustments.append(f"Baseline from Garmin: {baseline:.1f} mi/week over the last 4 weeks, longest run {long_base:.1f} mi.")
    else:
        baseline = float(profile.get("weekly_miles") or 10)
        long_base = float(profile.get("long_run_miles") or 4)
        adjustments.append(f"No Garmin runs yet — using your stated {baseline:g} mi/week and {long_base:g} mi long run.")

    # 2. Compliance vs. what was prescribed last week -------------------------
    start_m = baseline
    last_ws = (this_week - timedelta(weeks=1)).isoformat()
    prev = next((h for h in (plan_history or []) if h["week_start"] == last_ws), None)
    last_actual = completed[-1]["miles"] if completed else 0.0
    if prev and prev["planned_miles"]:
        ratio = last_actual / prev["planned_miles"]
        if ratio < 0.7:
            start_m = min(baseline, last_actual * 1.1 if last_actual else baseline * 0.8)
            adjustments.append(
                f"Last week you ran {last_actual:.1f} of {prev['planned_miles']:.1f} planned miles "
                f"({ratio:.0%}). Progression held — rebuilding from where you are, not where the plan hoped."
            )
        elif ratio > 1.2:
            adjustments.append(
                f"Last week you ran {last_actual:.1f} mi vs {prev['planned_miles']:.1f} planned (+{ratio - 1:.0%}). "
                "Extra miles raise injury risk more than they raise fitness; stick closer to plan."
            )
        else:
            start_m = max(baseline, last_actual)
            adjustments.append(f"Last week: {last_actual:.1f}/{prev['planned_miles']:.1f} mi ({ratio:.0%}) — on track, progressing.")

    # 3. Load spike -----------------------------------------------------------
    rest_hr = next((d_["resting_hr"] for d_ in reversed(daily) if d_.get("resting_hr")), None) or float(profile.get("resting_hr") or 60)
    max_hr = float(profile.get("max_hr") or (208 - 0.7 * int(profile.get("age") or 35)))
    ratio = an.acwr(activities, max_hr, rest_hr, today)
    load_factor = 1.0
    if ratio["ratio"] > 1.5:
        load_factor = 0.8
        adjustments.append(f"Load spike: acute:chronic ratio {ratio['ratio']:.2f} (>1.5). This week cut 20%, hard sessions made easy.")
    elif ratio["ratio"] > 1.3:
        load_factor = 0.92
        adjustments.append(f"Load creeping up (ratio {ratio['ratio']:.2f}). This week held below plan.")

    # 4. Readiness ------------------------------------------------------------
    rd = an.readiness(daily, checkins, today)
    swap_quality = rd.score < 45 or load_factor <= 0.8
    pain = any(c.get("pain") for c in checkins if c["day"] >= (today - timedelta(days=3)).isoformat())
    if pain:
        load_factor = min(load_factor, 0.6)
        adjustments.append("You flagged pain: this week is a recovery week (runs pain-free only, swap for bike/elliptical "
                           "if it hurts). If it lasts >3-5 days or changes your stride, see a physio/sports doc.")
    elif rd.score < 45:
        load_factor = min(load_factor, 0.85)
        adjustments.append(f"Readiness {rd.score}/100 ({'; '.join(rd.reasons)}). Quality session swapped for easy running.")

    # 5. Fitness → paces ------------------------------------------------------
    vdot, vsrc = an.estimate_vdot(activities, race_predictions, today)
    if not vdot and profile.get("recent_race_time_s") and profile.get("recent_race_m"):
        vdot = round(an.vdot_from_race(profile["recent_race_m"], profile["recent_race_time_s"]), 1)
        vsrc = "the race result you entered"
    paces = an.training_paces(vdot) if vdot else {}
    pred = an.race_time_for_vdot(vdot, config.MARATHON_M) if vdot else None

    # Build the curve ---------------------------------------------------------
    curve = _volume_curve(start_m, long_base, n, profile)
    runs_per_week = int(profile.get("runs_per_week") or 4)
    layout = LAYOUTS.get(runs_per_week, LAYOUTS[4])
    first = bool(profile.get("first_marathon", True))
    weeks: list[Week] = []
    for i, (ws, (miles, longm)) in enumerate(zip(weeks_list, curve)):
        ph = _phase(i, n)
        if i == 0 and load_factor < 1:
            miles, longm = _round_half(miles * load_factor), _round_half(longm * max(load_factor, 0.75))
        week = Week(index=i, start=ws.isoformat(), phase=ph, miles=miles, long_run=longm)
        roles = dict(layout)
        if ph == "Race":
            roles = {1: "E", 3: "Q", 5: "E", 6: "R"}
        others = [k for k, r in roles.items() if r not in ("L", "R")]
        rest_miles = max(0.0, miles - longm)
        q_share = 1.25  # quality days a bit longer than easy days
        weights = {k: (q_share if roles[k].startswith("Q") else 1.0) for k in others}
        tot_w = sum(weights.values()) or 1
        s_days = STRENGTH_DAYS.get(runs_per_week, [0, 3])
        if ph in ("Peak", "Taper", "Race"):
            s_days = s_days[:1]
        for wd in range(7):
            day = ws + timedelta(days=wd)
            role = roles.get(wd)
            strength = ""
            if wd in s_days:
                t, body = STRENGTH[ph]
                strength = f"{t}: {body}"
            if role is None:
                kind = "strength" if strength else "rest"
                title = "Rest day" if not strength else "Strength + rest from running"
                detail = ("Optional 30-45 min easy bike, swim or brisk walk — burns calories with zero impact."
                          if wd not in (5,) and ph not in ("Race",) else "Full rest. Legs up, hydrate, sleep.")
                week.sessions.append(Session(day.isoformat(), WEEKDAYS[wd], kind, title, 0.0, detail, strength))
                continue
            if role == "R":
                week.sessions.append(Session(day.isoformat(), WEEKDAYS[wd], "race", f"🏁 {config.RACE_NAME}",
                                             26.2,
                                             f"7:00 AM, Newport. Goal pace {config.fmt_pace(pred / config.MARATHON_MI) if pred else 'by feel'}. "
                                             "First 3 mi 10-15 s/mi slower than goal; 60-90 g carbs/hour; drink to thirst.",
                                             ""))
                continue
            if role == "L":
                title, detail = _long(ph, longm, paces, i, first)
                week.sessions.append(Session(day.isoformat(), WEEKDAYS[wd], "long", title, longm, detail, strength))
                continue
            m = _round_half(rest_miles * weights[wd] / tot_w)
            if ph == "Race":
                m = 2.0 if wd == 5 else min(m, 4.0)
            if role.startswith("Q") and not (i == 0 and swap_quality):
                title, detail = _quality(ph, role, m, paces, i)
                week.sessions.append(Session(day.isoformat(), WEEKDAYS[wd], "quality", title, m, detail, strength))
            else:
                ez = _rng(paces, "Easy / long") if paces else "conversational pace"
                week.sessions.append(Session(day.isoformat(), WEEKDAYS[wd], "easy", "Easy run", m,
                                             f"{m:g} mi at {ez}. You should be able to talk in full sentences.",
                                             strength))
        week.miles = round(sum(s.miles for s in week.sessions), 1)
        week.focus = {
            "Base": "Aerobic base + strength foundation. Consistency beats intensity.",
            "Build": "Add threshold work and marathon-pace running. Long run grows.",
            "Peak": "Biggest weeks. Protect sleep and fueling — no aggressive dieting now.",
            "Taper": "Volume drops, intensity stays. Trust the training; eat at maintenance.",
            "Race": "Rest, carb-load the last 2-3 days (8-10 g/kg/day), lay out your kit.",
        }[ph]
        weeks.append(week)

    if pred:
        adjustments.append(f"Current fitness (VDOT {vdot}, from {vsrc}) predicts ≈ {config.fmt_time(pred)} "
                           f"({config.fmt_pace(pred / config.MARATHON_MI)}). Paces update as you get fitter.")
    return Plan(
        generated=today.isoformat(), vdot=vdot, vdot_source=vsrc, predicted_marathon_s=pred, paces=paces,
        baseline_miles=round(baseline, 1), peak_miles=max(w.miles for w in weeks[:-1]) if n > 1 else weeks[0].miles,
        weeks=weeks, adjustments=adjustments, readiness=rd,
    )


def compliance(plan_history: list[dict[str, Any]], activities: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
    """Planned vs actual miles for each finished week we froze a plan for."""
    today = today or date.today()
    actual = {w["week"].isoformat(): w["miles"] for w in an.weekly_miles(activities, weeks=30, today=today)}
    return [{"week": h["week_start"], "planned": h["planned_miles"], "actual": round(actual.get(h["week_start"], 0.0), 1)}
            for h in plan_history]
