# 🏃 Half Marathon Coach: Garmin-powered, adaptive training for the Jersey City Half Marathon

**Race:** Jersey City Half Marathon (13.1 mi), **Sunday April 18, 2027**, 7:00 AM at Newport.
**Goals:** finish strong and lose weight safely along the way.

This app pulls your runs and health data from Garmin Connect. It also asks you
for a short check-in (weight, waist, soreness, energy, pain). From those two
sources it rebuilds your **running plan, strength plan, and fuel/weight plan**
every time you sync. Every change comes with a plain-English reason.

![Today](docs/today.png)

| Full plan to race day | Running analytics | Weight & fuel |
|---|---|---|
| ![](docs/plan.png) | ![](docs/running.png) | ![](docs/weight.png) |

## Quick start

```bash
cd marathon-coach
python3 -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements.lock   # exact, audited, hash-verified versions

streamlit run app.py          # opens the dashboard at http://localhost:8501 (this computer only)
```

1. **First run:** answer the setup questions: age, height, weight (~150 lb), goal
   weight, recent mileage, longest run, and runs per week.
2. **Sidebar → Log in to Garmin (one time):** use your Garmin email and password,
   plus the MFA code if your account has one. Your password goes only to Garmin and
   is never saved. Login tokens are saved to `~/.garminconnect`, so after that one
   login you only press **Sync now**.
3. **Every week:** fill in the **Check-in** tab and sync after runs. The plan adapts.

To explore before connecting, press **Load demo data** in the sidebar.

Prefer a terminal?

```bash
python cli.py setup      # initial questionnaire
python cli.py login      # Garmin login (once)
python cli.py sync       # pull new data
python cli.py checkin    # weekly check-in (add --push-weight to send weight to Garmin)
python cli.py plan       # this week's plan + reasons
python cli.py report --out report.md   # summary you can paste to Claude for a second opinion
```

## Phone app + Garmin Personal API (no password)

`phone/index.html` is the phone app, published as a private Claude artifact.
`coach/garmin_personal.py` feeds it from Garmin's official, read-only
**Personal API**:

1. In Garmin Connect, create a Personal API key and save it as the
   `GARMIN_PERSONAL_API_KEY` environment variable of the Claude cloud
   environment. Never put it in the repo or the chat.
2. A scheduled task (6:41 AM and 8:41 PM Eastern) runs
   `python -m coach.garmin_personal --out .sync/garmin.json`. The output is
   numbers only, and `.sync/` is gitignored. The task then writes the result
   into the artifact's `garmin/latest` document, which only the owner can read
   or write.
3. The app shows a recovery score (last night's HRV, resting HR, sleep and
   Body Battery compared with your own 4-week normal), a post-run report
   (splits, HR zones, cadence, stride, ground contact, HR drift, training
   effect), your next session with adjustments, and 4-week trends. Garmin runs
   feed the adaptive half-marathon plan.

Endpoints verified on `personal.connectapi.garmin.com`: daily summary, sleep,
HRV range, Body Battery, stress, steps, VO₂max, weight range, activity
search, activity details and FIT download. Garmin's own Training Readiness,
Training Status and race predictor are *not* exposed, so readiness is
computed here.

## What it pulls from Garmin (desktop dashboard)

| Data | Used for |
|---|---|
| Activities (distance, time, HR, cadence, training effect) | weekly mileage, long runs, pace trends, aerobic efficiency, load |
| Garmin race predictions / VO₂max | fitness estimate (VDOT), training paces, predicted finish time |
| Resting HR, HRV, sleep, Training Readiness, Body Battery, stress | daily readiness score |
| Weigh-ins (Index scale or manual) | weight trend, mixed with your check-ins |

## How it adapts

| Signal | What the coach does |
|---|---|
| You ran less than 70% of last week's plan | Holds progression and rebuilds from where you actually are |
| You ran more than 120% of last week's plan | Warns you: extra miles add injury risk faster than fitness |
| 7-day load vs 28-day load (acute:chronic ratio) above 1.3 / 1.5 | Keeps this week below plan / cuts 20% and drops hard sessions |
| Readiness below 45 (HRV drop, resting HR up 5+ bpm, short sleep, soreness, low energy) | Swaps the hard session for easy running |
| Pain flagged in a check-in | Recovery week, cross-training option, and advice to see a physio |
| Fitness improves | Paces and predicted time update on their own |
| Weight trend slower than target | Trims about 150 kcal a day, mostly from rest days |
| Weight dropping faster than 1% of body weight a week | Adds about 250 kcal a day (protects muscle and lowers RED-S risk) |
| You log average calories eaten | Works out your real daily burn and recalibrates the targets |

Plan structure: **Base → Build → Peak (3 weeks) → Taper (1 week) → Race week**, for the half marathon (13.1 mi).
- Long runs are on Sundays because race day is a Sunday.
- Every 4th week is a cutback week.
- Weekly mileage (all runs added up) peaks around **25 mi** (40 if it is not your first half). Race week is about 7 mi of easy running plus the race. Long runs peak at **12 miles** (14 for experienced runners) two weeks before the race, alternating with ~9-mile weeks.
- Strength training happens 2× a week in base/build, then tapers to mobility work.

**Weight plan:** lose about 0.5–0.75 lb a week in base and build, less in peak, and
none in the final three weeks. Long-run days are always fully fueled, and protein
is set at 2 g/kg. The app shows a realistic race-day weight projection. Each pound
lost is worth about 1–2 s/mile at race pace.

## Project layout

```
coach/
  garmin_sync.py   Garmin login (token reuse, MFA) and incremental sync into SQLite
  storage.py       local SQLite: profile, check-ins, activities, daily metrics, frozen weekly plans
  analytics.py     VDOT/paces, weekly load, acute:chronic ratio, weight trend (EWMA), readiness
  planner.py       adaptive running and strength plan
  nutrition.py     calorie and macro targets that adapt to your weight trend
  service.py       wires everything together and writes the coach report
  demo.py          realistic fake data
app.py             Streamlit dashboard
cli.py             command-line version
tests/             pytest suite (includes a fake Garmin client)
```

All data stays on your machine in `data/coach.db` (git-ignored).

## Research: open-source projects this builds on or learns from

| Project | What it is | How it's used here |
|---|---|---|
| [cyberjunky/python-garminconnect](https://github.com/cyberjunky/python-garminconnect) | The most complete Python wrapper for Garmin Connect (100+ endpoints) | **Main dependency.** Version 0.3.20+ has its own login, after Garmin's March 2026 login change broke `garth` |
| [matin/garth](https://github.com/matin/garth) | Garmin SSO/OAuth library that older tools relied on | **Not used.** [Deprecated](https://garth.readthedocs.io/) since Garmin changed its auth flow |
| [arpanghosh8453/garmin-grafana](https://github.com/arpanghosh8453/garmin-grafana) | Garmin → InfluxDB → Grafana dashboards (Docker) | Inspiration for the recovery panels. A good add-on if you want a full Grafana setup |
| [tcgoetz/GarminDB](https://github.com/tcgoetz/GarminDB) | Downloads and parses Garmin FIT files into SQLite | Inspiration for keeping a local SQLite cache |
| [mlorentedev/garsync](https://github.com/mlorentedev/garsync) | Garmin → SQLite → FastAPI → web dashboard | Same local-first approach |
| Jack Daniels' *Running Formula* (VDOT) | Formulas linking race performance to training paces | `analytics.py` implements them; tests check them against Daniels' tables |

**If Garmin login breaks:** Garmin changes its login flow from time to time. Run
`pip install -U garminconnect` first; that is almost always the fix. Delete
`~/.garminconnect` and log in again if old tokens are still being rejected.

## Security

This app handles your Garmin login and personal health data, so it's locked down by default:

| Area | Protection |
|---|---|
| **Dependencies** | Every package is pinned in `requirements.lock` with SHA-256 hashes, so a tampered or substituted package fails to install. `pip-audit` reported **no known vulnerabilities** across all 40 packages (Dec 9, 2026). |
| **Ongoing checks** | A GitHub Actions workflow runs `pip-audit`, `bandit` and the tests on every change and **weekly**, so newly published vulnerabilities get caught. Dependabot opens PRs for security updates. |
| **Garmin password** | Never written to disk, logs or the database. The CLI reads it with `getpass` (no echo). The web form clears it right after submit. Only OAuth tokens are kept, in `~/.garminconnect`, owner-only (`0600` file in a `0700` folder, with symlink protection). Delete that folder to sign out. |
| **Network exposure** | `.streamlit/config.toml` binds the dashboard to `127.0.0.1`: it can't be reached from your Wi-Fi or the internet. XSRF protection is on, Streamlit telemetry is off, and error details aren't shown in the browser. |
| **Your data** | Stays on your machine in `data/coach.db` (git-ignored), with owner-only permissions (`0600`). Nothing is sent anywhere except to Garmin itself. |
| **Database queries** | All values are bound parameters. Column names come from fixed allow-lists, and tests check that injection attempts are rejected. |
| **Garmin library choice** | `garminconnect` 0.3.22 has its own maintained login. The deprecated `garth` library is not used. |

**Your part:**
- Install with `--require-hashes -r requirements.lock`.
- Don't change `server.address` to `0.0.0.0`.
- Update deps when Dependabot or the weekly audit flags something: run `uv pip compile requirements.txt --generate-hashes --universal -o requirements.lock`, then `pip-audit -r requirements.lock`.
- Turn on two-factor authentication on your Garmin account (the app supports MFA).

To re-run the checks yourself:

```bash
pip install pip-audit bandit
pip-audit -r requirements.lock --require-hashes --disable-pip
bandit -q -r coach app.py cli.py
```

## Run the tests

```bash
pip install pytest && python -m pytest -q
```

---
*This app gives general training guidance, not medical advice. Check with a doctor
before starting a new training or weight-loss program, and stop running if you
have pain that changes your stride.*
