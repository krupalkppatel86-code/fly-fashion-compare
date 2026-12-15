#!/usr/bin/env python3
"""Command-line coach.

  python cli.py setup       # one-time questionnaire (initial data)
  python cli.py login       # log in to Garmin once (tokens saved to ~/.garminconnect)
  python cli.py sync        # pull new runs + health data from Garmin
  python cli.py checkin     # weekly check-in: weight, waist, soreness, pain...
  python cli.py plan        # this week's adaptive plan
  python cli.py report      # markdown summary (save or paste to Claude)
  python cli.py demo        # load fake data to try everything out
"""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import date

from coach import config, garmin_sync, service
from coach.storage import Store


def ask(prompt: str, cast=str, default=None):
    suffix = f" [{default}]" if default is not None else ""
    while True:
        raw = input(f"{prompt}{suffix}: ").strip()
        if not raw and default is not None:
            return default
        if not raw:
            continue
        try:
            return cast(raw)
        except ValueError:
            print("  ↳ please enter a valid value")


def yes(raw: str) -> bool:
    return raw.lower().startswith("y")


def cmd_setup(store: Store, _a) -> None:
    p = store.get_profile()
    print(f"Let's set up your {config.RACE_NAME} plan ({config.RACE_DATE:%b %d, %Y}).\n")
    vals = dict(
        name=ask("Your first name", str, p.get("name", "")),
        age=ask("Age", int, p.get("age")),
        sex=ask("Sex (male/female) — used only for calorie math", str, p.get("sex", "male")),
        height_in=ask("Height in inches (5'8\" = 68)", float, p.get("height_in")),
        weight_lb=ask("Current weight (lb)", float, p.get("weight_lb", 150)),
        goal_weight_lb=ask("Goal weight (lb)", float, p.get("goal_weight_lb")),
        weekly_miles=ask("Miles per week lately (Garmin data will override)", float, p.get("weekly_miles", 12)),
        long_run_miles=ask("Longest run in the last month (mi)", float, p.get("long_run_miles", 5)),
        runs_per_week=ask("Runs per week you can commit to (3-6)", int, p.get("runs_per_week", 4)),
        first_marathon=yes(ask("Is this your first half marathon? (y/n)", str, "y" if p.get("first_marathon", True) else "n")),
    )
    race = ask("Recent race result for pace setting, e.g. '10k 52:30' (blank to skip)", str, "")
    if race:
        try:
            dist_s, t = race.split()
            dist = {"5k": 5000, "10k": 10000, "half": 21097.5, "hm": 21097.5, "marathon": config.FULL_MARATHON_M}[dist_s.lower()]
            parts = [int(x) for x in t.split(":")]
            secs = sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
            vals.update(recent_race_m=dist, recent_race_time_s=secs)
        except (ValueError, KeyError):
            print("  ↳ couldn't parse that; skipping")
    store.set_profile(**vals)
    store.save_checkin(date.today().isoformat(), weight_lb=vals["weight_lb"])
    print("\nSaved. Next: `python cli.py login` then `python cli.py sync`.")


def _client(interactive: bool = True):
    try:
        return garmin_sync.connect()
    except garmin_sync.GarminUnavailable:
        if not interactive:
            raise
    email = input("Garmin email: ").strip()
    pw = getpass.getpass("Garmin password (not stored): ")
    return garmin_sync.connect(email, pw, mfa_callback=lambda: input("MFA code from email/app: ").strip())


def cmd_login(_store: Store, _a) -> None:
    g = _client()
    print(f"Logged in as {g.get_full_name()}. Tokens saved to {config.TOKEN_DIR}.")


def cmd_sync(store: Store, a) -> None:
    g = _client()
    counts = garmin_sync.sync(g, store, days=a.days, progress=lambda m: print("  " + m, end="\r"))
    print(f"\nSynced {counts['activities']} activities, {counts['days']} days of health data, "
          f"{counts['weigh_ins']} weigh-ins.")


def cmd_checkin(store: Store, a) -> None:
    today = date.today().isoformat()
    print("Weekly check-in (Enter to skip a question)")
    def opt(prompt, cast):
        raw = input(f"{prompt}: ").strip()
        return cast(raw) if raw else None
    fields = dict(
        weight_lb=opt("Weight this morning (lb)", float),
        waist_in=opt("Waist at navel (in)", float),
        sleep_quality=opt("Sleep quality this week 1-5", int),
        energy=opt("Energy 1-5", int),
        soreness=opt("Muscle soreness 1-5 (5 = very sore)", int),
        pain=1 if yes(input("Any pain that changes how you run? (y/n): ") or "n") else 0,
    )
    if fields["pain"]:
        fields["pain_note"] = input("Where / what kind? ").strip()
    fields["avg_calories"] = opt("Average daily calories eaten, if you track (helps calibrate)", int)
    fields["notes"] = input("Anything else? ").strip() or None
    fields = {k: v for k, v in fields.items() if v is not None}
    store.save_checkin(today, **fields)
    if fields.get("weight_lb") and a.push_weight:
        garmin_sync.push_weight(_client(), fields["weight_lb"], today)
        print("Weight sent to Garmin Connect.")
    print("Saved. Your plan has been re-evaluated:\n")
    cmd_plan(store, a)


def cmd_plan(store: Store, _a) -> None:
    s = service.load(store)
    p, wk = s.plan, s.plan.current_week()
    print(f"Readiness {p.readiness.score}/100 — {p.readiness.label}")
    print(f"Week {wk.index + 1}/{len(p.weeks)} · {wk.phase} · {wk.miles:g} mi · {wk.focus}\n")
    for x in wk.sessions:
        print(f"{x.weekday} {x.day[5:]}  {x.title:<28} {x.miles:>5.1f} mi  {x.detail}")
        if x.strength:
            print(f"{'':12}+ {x.strength}")
    print("\nWhy:")
    for adj in p.adjustments:
        print(f" • {adj}")


def cmd_report(store: Store, a) -> None:
    md = service.coach_report(service.load(store))
    if a.out:
        open(a.out, "w").write(md)
        print(f"Wrote {a.out}")
    else:
        print(md)


def cmd_demo(store: Store, _a) -> None:
    from coach import demo
    demo.seed(store)
    print(f"Demo data loaded into {store.path}. Run `streamlit run app.py`.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", help="path to the SQLite file (default data/coach.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    sub.add_parser("login")
    sp = sub.add_parser("sync")
    sp.add_argument("--days", type=int, help="how many days back (default: since last sync, 120 the first time)")
    sc = sub.add_parser("checkin")
    sc.add_argument("--push-weight", action="store_true", help="also send the weight to Garmin Connect")
    sub.add_parser("plan")
    sr = sub.add_parser("report")
    sr.add_argument("--out")
    sub.add_parser("demo")
    a = ap.parse_args(argv)
    store = Store(a.db)
    if a.cmd not in ("setup", "login", "demo", "sync") and not store.has_profile():
        print("Run `python cli.py setup` first (or `python cli.py demo`).")
        return 1
    globals()[f"cmd_{a.cmd}"](store, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
