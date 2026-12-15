"""One place that wires storage + analytics + planner + nutrition together."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from . import analytics as an
from . import config
from .nutrition import NutritionPlan, build_nutrition
from .planner import Plan, build_plan, compliance
from .storage import Store


@dataclass
class CoachState:
    profile: dict
    activities: list
    daily: list
    checkins: list
    plan: Plan
    nutrition: NutritionPlan
    compliance: list


def load(store: Store, today: date | None = None, freeze: bool = True) -> CoachState:
    today = today or date.today()
    profile = store.get_profile()
    activities = store.activities()
    daily = store.daily()
    checkins = store.checkins()
    history = store.plan_history()
    plan = build_plan(profile, activities, daily, checkins, history,
                      store.snapshot("race_predictions"), today)
    if freeze:
        # Lock in what was prescribed this week the first time we see it, so next
        # week's compliance check compares against the real prescription.
        wk = plan.current_week()
        store.freeze_week(wk.start, datetime.now().isoformat(timespec="seconds"), wk.miles,
                          {"phase": wk.phase, "sessions": [s.__dict__ for s in wk.sessions],
                           "adjustments": plan.adjustments})
        history = store.plan_history()
    nutrition = build_nutrition(profile, checkins, daily, activities, plan.current_week().phase, today,
                                long_miles=plan.current_week().long_run)
    return CoachState(profile, activities, daily, checkins, plan, nutrition, compliance(history, activities, today))


def coach_report(s: CoachState, today: date | None = None) -> str:
    """Markdown summary — paste it to Claude (or any coach) for a second opinion."""
    today = today or date.today()
    p, n = s.plan, s.nutrition
    wk = p.current_week()
    weeks = an.weekly_miles(s.activities, 6, today)
    lines = [
        f"# Half marathon coach report — {today:%a %b %d, %Y}",
        f"**{config.RACE_NAME}: {config.RACE_DATE:%B %d, %Y}** — {(config.RACE_DATE - today).days} days / "
        f"{len(p.weeks)} training weeks left.",
        "",
        "## Status",
        f"- Readiness: **{p.readiness.score}/100 — {p.readiness.label}** ({'; '.join(p.readiness.reasons)})",
        f"- Fitness: VDOT {p.vdot or '–'} ({p.vdot_source}); predicted half marathon **{config.fmt_time(p.predicted_race_s)}**",
        f"- Weight trend: {n.trend_weight or '–'} lb, "
        f"{'losing %.2f lb/wk' % n.actual_rate if n.actual_rate is not None else 'not enough data'}; "
        f"target {n.target_rate} lb/wk; goal {n.goal_weight or '–'} lb; projected race weight {n.projected_race_weight or '–'} lb",
        "",
        "## Last 6 weeks (miles / runs / long run)",
        *[f"- {w['week']:%b %d}: {w['miles']:.1f} mi / {w['runs']} / {w['long']:.1f}" for w in weeks],
        "",
        "## Why the plan looks the way it does",
        *[f"- {a}" for a in p.adjustments],
        "",
        f"## This week — {wk.phase} ({wk.miles:g} mi). {wk.focus}",
        *[f"- **{x.weekday} {x.day[5:]}** {x.title}" + (f" — {x.miles:g} mi" if x.miles else "") + f": {x.detail}"
          + (f" *+ {x.strength.split(':')[0]}*" if x.strength else "") for x in wk.sessions],
        "",
        "## Fueling targets",
        *[f"- {k}: {v['kcal']} kcal (P {v['protein_g']} g / C {v['carbs_g']} g / F {v['fat_g']} g)" for k, v in n.targets.items()],
        *[f"- {m}" for m in n.messages],
    ]
    return "\n".join(lines)
