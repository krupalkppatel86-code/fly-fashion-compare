"""Garmin Personal API sync (official, read-only, no password).

Garmin issues a personal API key (Garmin Connect > Settings > Personal API).
The key is exchanged for a 24-hour bearer token, which is then used for
read-only GETs against personal.connectapi.garmin.com.

Security notes
- Standard library only (urllib + ssl): no third-party code touches the key.
- The key is read from the GARMIN_PERSONAL_API_KEY environment variable and
  is never logged, printed or written to disk; the token lives in memory only.
- Every request goes to one fixed HTTPS host with certificate verification on
  (the default SSL context) and a timeout. Path parameters are dates we format
  ourselves or integer activity ids, never free text.
- The output keeps numbers only: no names, display names, GPS tracks or ids
  other than Garmin's numeric activity id.

Usage:  python -m coach.garmin_personal --out garmin.json [--days 28]
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import statistics as stats
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

# Fixed https host; TOKEN_PATH is a URL path, not a secret.
HOST = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"  # nosec B105
KEY_ENV = "GARMIN_PERSONAL_API_KEY"
M_PER_MI = 1609.344
TIMEOUT = 40


class GarminError(RuntimeError):
    """Raised with a message that never contains the key or token."""


# --------------------------------------------------------------------------- client
class Client:
    def __init__(self, key: str | None = None, opener=None):
        key = key or os.environ.get(KEY_ENV, "")
        if not key or any(c.isspace() for c in key.strip()):
            raise GarminError(f"{KEY_ENV} is not set (or is malformed)")
        self._ctx = ssl.create_default_context()
        self._open = opener or (lambda req: urllib.request.urlopen(req, timeout=TIMEOUT, context=self._ctx))  # nosec B310
        self._token = self._exchange(key.strip())

    def _exchange(self, key: str) -> str:
        req = urllib.request.Request(HOST + TOKEN_PATH, method="POST", data=b"",
                                     headers={"Authorization": "ApiKey " + key, "Accept": "*/*"})
        try:
            with self._open(req) as r:
                tok = r.read().decode().strip()
        except urllib.error.HTTPError as e:
            raise GarminError(f"token exchange failed: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise GarminError(f"token exchange failed: {e.reason}") from None
        if tok.count(".") != 2:
            raise GarminError("token exchange returned an unexpected response")
        return tok

    def get(self, path: str, params: dict | None = None, accept: str = "application/json"):
        """GET a JSON path. Returns parsed JSON, or None for 204/404 (no data)."""
        if not path.startswith("/") or ".." in path:
            raise ValueError("bad path")
        url = HOST + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self._token, "Accept": accept})
        for attempt in range(3):
            try:
                with self._open(req) as r:
                    body = r.read()
                    return json.loads(body) if body else None
            except urllib.error.HTTPError as e:
                if e.code in (204, 404):
                    return None
                if e.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(10 * (attempt + 1) if e.code == 429 else 2)
                    continue
                raise GarminError(f"GET {path.split('?')[0]} failed: HTTP {e.code}") from None
            except urllib.error.URLError as e:
                if attempt < 2:
                    time.sleep(2)
                    continue
                raise GarminError(f"GET failed: {e.reason}") from None
        return None


# --------------------------------------------------------------------------- helpers
def _num(v, nd=1):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return round(float(v), nd)


def _iso(d: date) -> str:
    return d.isoformat()


def _is_run(a: dict) -> bool:
    key = ((a.get("activityType") or {}).get("typeKey") or "").lower()
    return "running" in key or key in ("track_running", "treadmill_running", "trail_running")


# --------------------------------------------------------------------------- shaping
def shape_day(d: str, summary: dict | None, sleep: dict | None) -> dict:
    s, sl = summary or {}, sleep or {}
    scores = sl.get("sleepScores") or {}
    sleep_s = sl.get("sleepTimeSeconds")
    return {
        "d": d,
        "sleepH": _num(sleep_s / 3600, 2) if isinstance(sleep_s, (int, float)) and sleep_s > 0 else None,
        "sleepScore": _num((scores.get("overall") or {}).get("value"), 0),
        "deepH": _num((sl.get("deepSleepSeconds") or 0) / 3600, 2) if sleep_s else None,
        "remH": _num((sl.get("remSleepSeconds") or 0) / 3600, 2) if sleep_s else None,
        "resp": _num(sl.get("averageRespirationValue")),
        "rhr": _num(s.get("restingHeartRate"), 0),
        "rhr7": _num(s.get("lastSevenDaysAvgRestingHeartRate"), 0),
        "bbWake": _num(s.get("bodyBatteryAtWakeTime"), 0),
        "bbHigh": _num(s.get("bodyBatteryHighestValue"), 0),
        "bbLow": _num(s.get("bodyBatteryLowestValue"), 0),
        "stress": _num(s.get("averageStressLevel"), 0),
        "steps": _num(s.get("totalSteps"), 0),
    }


def shape_run(a: dict) -> dict:
    dist = a.get("distance") or 0
    dur = a.get("duration") or 0
    mi = dist / M_PER_MI
    zones = [_num((a.get(f"hrTimeInZone_{i}") or 0) / 60, 1) for i in range(1, 6)]
    return {
        "id": int(a["activityId"]),
        "date": str(a.get("startTimeLocal", ""))[:10],
        "start": str(a.get("startTimeLocal", ""))[11:16],
        "type": ((a.get("activityType") or {}).get("typeKey") or "running"),
        "mi": _num(mi, 2),
        "min": _num(dur / 60, 1),
        "pace": _num(dur / mi, 0) if mi > 0.05 else None,  # sec per mile
        "hr": _num(a.get("averageHR"), 0),
        "maxHr": _num(a.get("maxHR"), 0),
        "cad": _num(a.get("averageRunningCadenceInStepsPerMinute"), 0),
        "stride": _num(a.get("avgStrideLength"), 0),          # cm
        "gct": _num(a.get("avgGroundContactTime"), 0),        # ms
        "vo": _num(a.get("avgVerticalOscillation"), 1),       # cm
        "vr": _num(a.get("avgVerticalRatio"), 1),             # %
        "power": _num(a.get("avgPower"), 0),
        "elevFt": _num((a.get("elevationGain") or 0) * 3.28084, 0),
        "kcal": _num(a.get("calories"), 0),
        "te": a.get("trainingEffectLabel") or None,
        "aTE": _num(a.get("aerobicTrainingEffect")),
        "anTE": _num(a.get("anaerobicTrainingEffect")),
        "bbDelta": _num(a.get("differenceBodyBattery"), 0),
        "zones": zones,  # minutes in HR zones 1..5
    }


def analyze_details(details: dict | None) -> dict:
    """Per-mile splits, HR drift (aerobic decoupling) and form from per-second data."""
    if not details or not details.get("activityDetailMetrics"):
        return {}
    idx = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}

    def col(key):
        i = idx.get(key)
        out = []
        for row in details["activityDetailMetrics"]:
            m = row.get("metrics") or []
            v = m[i] if i is not None and i < len(m) else None
            out.append(v if isinstance(v, (int, float)) else None)
        return out

    t = col("sumDuration") if "sumDuration" in idx else col("sumElapsedDuration")
    dist, hr, spd = col("sumDistance"), col("directHeartRate"), col("directSpeed")
    cad = col("directDoubleCadence") if "directDoubleCadence" in idx else col("directRunCadence")
    n = len(t)
    if n < 10 or all(v is None for v in dist):
        return {}

    # mile splits
    splits, seg_start, next_mark = [], 0, M_PER_MI
    last_t = last_d = 0.0
    for i in range(n):
        if dist[i] is None or t[i] is None:
            continue
        if dist[i] >= next_mark or i == n - 1:
            seg = range(seg_start, i + 1)
            seg_d = dist[i] - last_d
            seg_t = t[i] - last_t
            if seg_d > 0.15 * M_PER_MI and seg_t > 0:
                hrs = [hr[j] for j in seg if hr[j]]
                cds = [cad[j] for j in seg if cad[j]]
                splits.append({
                    "mi": _num(seg_d / M_PER_MI, 2),
                    "pace": _num(seg_t / (seg_d / M_PER_MI), 0),
                    "hr": _num(stats.mean(hrs), 0) if hrs else None,
                    "cad": _num(stats.mean(cds), 0) if cds else None,
                })
            seg_start, last_t, last_d = i + 1, t[i], dist[i]
            next_mark += M_PER_MI

    out = {"splits": splits}

    # HR drift: speed/HR in first vs second half, after a 10%/5-min warm-up
    total = next((v for v in reversed(t) if v is not None), 0) or 0
    if total >= 20 * 60:
        warm = max(300, 0.1 * total)
        pts = [(t[i], spd[i], hr[i]) for i in range(n)
               if t[i] is not None and t[i] >= warm and spd[i] and hr[i] and spd[i] > 0.5]
        if len(pts) > 20:
            mid = (warm + total) / 2
            a = [p for p in pts if p[0] < mid]
            b = [p for p in pts if p[0] >= mid]
            if a and b:
                ef1 = stats.mean(p[1] for p in a) / stats.mean(p[2] for p in a)
                ef2 = stats.mean(p[1] for p in b) / stats.mean(p[2] for p in b)
                out["driftPct"] = _num((ef1 - ef2) / ef1 * 100, 1)

    cds = [c for c in cad if c and c > 135]  # running strides only (walk breaks excluded)
    if len(cds) > 20:
        out["cadRun"] = _num(stats.median(cds), 0)
        out["cadSd"] = _num(stats.pstdev(cds), 1)
    if len(splits) >= 2:
        full = [s for s in splits if s["mi"] and s["mi"] > 0.9]
        if len(full) >= 2:
            out["fadeSec"] = _num(full[-1]["pace"] - full[0]["pace"], 0)
    return out


def run_notes(run: dict) -> list[str]:
    """Plain-language post-run observations (plan-agnostic)."""
    notes = []
    z = run.get("zones") or []
    tot = sum(v or 0 for v in z)
    if tot > 5:
        hard = ((z[3] or 0) + (z[4] or 0)) / tot
        easy = ((z[0] or 0) + (z[1] or 0)) / tot
        if hard > 0.4:
            notes.append(f"{round(hard*100)}% of the run was in HR zones 4-5. For easy runs, slow down "
                         "(walk breaks are fine) to keep most of it in zones 1-2.")
        elif easy > 0.7:
            notes.append(f"{round(easy*100)}% in zones 1-2: a true easy effort that builds aerobic base.")
    cad = run.get("cadRun") or run.get("cad")
    if cad and cad < 160:
        notes.append(f"Cadence {cad:.0f} spm. Try shorter, quicker steps, aiming for {min(cad+8, 170):.0f} spm "
                     "at the same pace. It reduces impact per step.")
    gct = run.get("gct")
    if gct and gct > 300:
        notes.append(f"Ground contact {gct:.0f} ms is long, which is typical at slow paces. Quicker cadence and "
                     "strides help.")
    d = run.get("driftPct")
    if d is not None:
        if d > 8:
            notes.append(f"Heart rate drifted {d:.1f}% relative to pace in the second half. Aerobic endurance is "
                         "still building. Hydrate and start slower.")
        elif d < 5:
            notes.append(f"HR drift only {d:.1f}%: good aerobic durability at this pace.")
    f = run.get("fadeSec")
    if f is not None and f > 30:
        notes.append(f"The last full mile was {f:.0f}s/mi slower than the first. Try an even or negative split.")
    elif f is not None and f < -20:
        notes.append("Negative split: you finished faster than you started. Nice pacing.")
    return notes


def readiness(days: list[dict]) -> dict:
    """0-100 readiness from last night's HRV, resting HR, sleep and Body Battery
    against your own 28-day baseline (research: Plews 2013, Buchheit 2014)."""
    today = next((d for d in reversed(days) if d.get("sleepH") or d.get("hrv")), None)
    if not today:
        return {"score": None, "level": "unknown", "date": None, "factors": []}
    past = [d for d in days if d["d"] < today["d"]][-28:]
    factors, wsum, total = [], 0.0, 0.0

    def add(name, score, weight, value, base, note):
        nonlocal wsum, total
        score = max(0.0, min(100.0, score))
        factors.append({"name": name, "score": round(score), "value": value, "base": base, "note": note})
        wsum += weight
        total += weight * score

    hv = [d["hrv"] for d in past if d.get("hrv")]
    if today.get("hrv") and len(hv) >= 5:
        m, sd = stats.mean(hv), max(stats.pstdev(hv), 3.0)
        zsc = (today["hrv"] - m) / sd
        note = "within your normal range" if abs(zsc) < 1 else ("below normal: recovery stress" if zsc < 0 else "above normal")
        add("HRV", 75 + 12.5 * min(zsc, 2), 0.35, today["hrv"], round(m), note)
    rh = [d["rhr"] for d in past if d.get("rhr")]
    if today.get("rhr") and len(rh) >= 5:
        b = stats.mean(rh)
        diff = today["rhr"] - b
        note = "normal" if abs(diff) < 3 else (f"{diff:+.0f} bpm above baseline: fatigue, illness or poor sleep" if diff > 0 else "below baseline")
        add("Resting HR", 80 - 8 * diff, 0.2, today["rhr"], round(b), note)
    if today.get("sleepH"):
        s = min(today["sleepH"] / 7.5, 1.0) * 100
        if today.get("sleepScore"):
            s = (s + today["sleepScore"]) / 2
        note = f"{today['sleepH']:.1f} h" + (f", score {today['sleepScore']:.0f}" if today.get("sleepScore") else "")
        add("Sleep", s, 0.25, today["sleepH"], 7.5, note)
    if today.get("bbWake") is not None:
        add("Body Battery", today["bbWake"], 0.2, today["bbWake"], None, f"{today['bbWake']:.0f} at wake")
    if not wsum:
        return {"score": None, "level": "unknown", "date": today["d"], "factors": factors}
    score = round(total / wsum)
    level = "ready" if score >= 65 else ("moderate" if score >= 45 else "low")
    return {"score": score, "level": level, "date": today["d"], "factors": factors}


# --------------------------------------------------------------------------- sync
def sync(client: Client, days: int = 28, run_days: int = 120, today: date | None = None,
         sleep_between: float = 0.3, prev: dict | None = None, refresh_days: int = 3) -> dict:
    """Pull and analyze. With `prev` (the last output), only the most recent
    `refresh_days` days are re-fetched; older days are reused (fewer API calls)."""
    today = today or date.today()
    reuse = {d["d"]: d for d in (prev or {}).get("days", []) if isinstance(d, dict) and d.get("d")}
    fresh_from = _iso(today - timedelta(days=refresh_days))
    warnings: list[str] = []

    def safe(label, fn):
        try:
            return fn()
        except GarminError as e:
            warnings.append(f"{label}: {e}")
            return None

    # daily wellness
    out_days = []
    for k in range(days, -1, -1):
        d = _iso(today - timedelta(days=k))
        if d < fresh_from and d in reuse and any(v is not None for kk, v in reuse[d].items() if kk != "d"):
            out_days.append({kk: v for kk, v in reuse[d].items() if kk not in ("hrv", "hrvWk", "hrvStatus")})
            continue
        summ = safe("summary", lambda: client.get("/usersummary-service/usersummary/daily", {"calendarDate": d}))
        slp = safe("sleep", lambda: client.get("/wellness-service/wellness/dailySleep", {"date": d}))
        out_days.append(shape_day(d, summ, slp))
        time.sleep(sleep_between)
    hrv = safe("hrv", lambda: client.get(f"/hrv-service/hrv/daily/{_iso(today - timedelta(days=days))}/{_iso(today)}")) or {}
    by_d = {d["d"]: d for d in out_days}
    for h in hrv.get("hrvSummaries") or []:
        dd = by_d.get(h.get("calendarDate"))
        if dd is not None:
            dd["hrv"] = _num(h.get("lastNightAvg"), 0)
            dd["hrvWk"] = _num(h.get("weeklyAvg"), 0)
            dd["hrvStatus"] = h.get("status")
    # an empty trailing day (not yet synced from the watch) adds nothing
    while out_days and all(v is None for k, v in out_days[-1].items() if k != "d"):
        out_days.pop()

    # runs
    acts = []
    for start in (0, 100):
        page = safe("activities", lambda: client.get("/activitylist-service/activities/search/activities",
                                                       {"start": start, "limit": 100})) or []
        acts += page
        if len(page) < 100 or (page and str(page[-1].get("startTimeLocal", ""))[:10] < _iso(today - timedelta(days=run_days))):
            break
    cutoff = _iso(today - timedelta(days=run_days))
    runs = [shape_run(a) for a in acts if _is_run(a) and str(a.get("startTimeLocal", ""))[:10] >= cutoff]
    runs.sort(key=lambda r: (r["date"], r["start"]))
    max_hr = max((r["maxHr"] or 0 for r in runs), default=None) or None

    # deep dive on the latest 3 runs
    for r in runs[-3:]:
        det = safe("details", lambda: client.get(f"/activity-service/activity/{int(r['id'])}/details",
                                                 {"maxChartSize": 2000}))
        r.update(analyze_details(det))
    for r in runs[-3:]:
        r["notes"] = run_notes(r)

    # VO2 max and weight
    vo2 = safe("vo2", lambda: client.get(f"/metrics-service/metrics/maxmet/daily/{_iso(today - timedelta(days=60))}/{_iso(today)}")) or []
    vo2v = [((x.get("generic") or {}).get("calendarDate"), (x.get("generic") or {}).get("vo2MaxPreciseValue")) for x in vo2]
    vo2v = [v for v in vo2v if v[1]]
    wt = safe("weight", lambda: client.get(
        f"/weight-service/weight/range/{_iso(today - timedelta(days=365))}/{_iso(today)}", {"includeAll": "true"})) or {}
    weights = []
    for w in wt.get("dailyWeightSummaries") or []:
        g = (w.get("latestWeight") or {}).get("weight")
        if g:
            weights.append({"d": w.get("summaryDate"), "lb": _num(g / 453.59237, 1)})
    weights.sort(key=lambda x: x["d"] or "")

    return {
        "v": 1,
        "source": "garmin-personal-api",
        "syncedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "days": out_days,
        "runs": runs,
        "maxHr": max_hr,
        "vo2max": [{"d": d, "v": _num(v, 1)} for d, v in vo2v],
        "weights": weights[-30:],
        "readiness": readiness(out_days),
        "warnings": warnings[:20],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync Garmin data via the official Personal API")
    ap.add_argument("--out", required=True, help="where to write the JSON summary")
    ap.add_argument("--days", type=int, default=28, choices=range(7, 91), metavar="7-90")
    ap.add_argument("--prev", help="previous output JSON; only recent days are re-fetched")
    ap.add_argument("--run-days", type=int, default=120, choices=range(14, 366), metavar="14-365")
    args = ap.parse_args(argv)
    try:
        prev = None
        if args.prev and os.path.exists(args.prev):
            with open(args.prev) as f:
                prev = json.load(f)
        data = sync(Client(), days=args.days, run_days=args.run_days, prev=prev)
    except GarminError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    r = data["readiness"]
    print(f"ok: {len(data['days'])} days, {len(data['runs'])} runs, readiness {r['score']} ({r['level']}), "
          f"{len(data['warnings'])} warnings -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
