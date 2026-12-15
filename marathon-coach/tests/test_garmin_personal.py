"""Tests for the Garmin Personal API sync, using a fake HTTP layer (no network)."""
import io
import json
import urllib.error
from datetime import date, timedelta

import pytest

from coach import garmin_personal as gp

TODAY = date(2026, 12, 15)
FAKE_TOKEN = "aaa.bbb.ccc"


def _details(n=1800, speed=2.8, hr0=140, hr_drift=10):
    desc = [{"metricsIndex": i, "key": k} for i, k in enumerate(
        ["sumDuration", "sumDistance", "directHeartRate", "directSpeed", "directDoubleCadence"])]
    rows = [{"metrics": [t, t * speed, hr0 + hr_drift * t / n, speed, 165.0]} for t in range(0, n, 2)]
    return {"metricDescriptors": desc, "activityDetailMetrics": rows}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make_opener(seen, fail=()):
    def opener(req):
        url = req.full_url
        seen.append((req.get_method(), url, dict(req.header_items())))
        path = url.split("connectapi.garmin.com", 1)[1].split("?")[0]
        if any(f in path for f in fail):
            raise urllib.error.HTTPError(url, 500, "x", {}, None)
        if path == gp.TOKEN_PATH:
            return FakeResp(FAKE_TOKEN.encode())
        if path.startswith("/usersummary-service/usersummary/daily"):
            d = url.split("calendarDate=")[1]
            return FakeResp(json.dumps({"calendarDate": d, "restingHeartRate": 55, "bodyBatteryAtWakeTime": 80,
                                        "averageStressLevel": 30, "totalSteps": 8000, "displayName": "secret"}).encode())
        if path.startswith("/wellness-service/wellness/dailySleep"):
            return FakeResp(json.dumps({"sleepTimeSeconds": 27000, "deepSleepSeconds": 5400,
                                        "sleepScores": {"overall": {"value": 80}}}).encode())
        if path.startswith("/hrv-service/hrv/daily/"):
            return FakeResp(json.dumps({"hrvSummaries": [
                {"calendarDate": (TODAY - timedelta(days=k)).isoformat(), "lastNightAvg": 50 + (k % 3), "weeklyAvg": 50,
                 "status": "BALANCED"} for k in range(28)]}).encode())
        if path.startswith("/activitylist-service/"):
            return FakeResp(json.dumps([{
                "activityId": 111, "startTimeLocal": "2026-12-14 07:00:00", "activityType": {"typeKey": "running"},
                "distance": 5040.0, "duration": 1800.0, "averageHR": 145, "maxHR": 160,
                "averageRunningCadenceInStepsPerMinute": 150, "ownerFullName": "Private Person",
                "hrTimeInZone_1": 60, "hrTimeInZone_2": 300, "hrTimeInZone_3": 600, "hrTimeInZone_4": 840, "hrTimeInZone_5": 0},
                {"activityId": 222, "startTimeLocal": "2026-12-13 07:00:00", "activityType": {"typeKey": "cycling"},
                 "distance": 20000.0, "duration": 3600.0}]).encode())
        if path.endswith("/details"):
            return FakeResp(json.dumps(_details()).encode())
        if path.startswith("/metrics-service/metrics/maxmet/"):
            return FakeResp(json.dumps([{"generic": {"calendarDate": "2026-12-10", "vo2MaxPreciseValue": 41.2}}]).encode())
        if path.startswith("/weight-service/"):
            return FakeResp(json.dumps({"dailyWeightSummaries": [
                {"summaryDate": "2026-12-01", "latestWeight": {"weight": 68038.9}}]}).encode())
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)
    return opener


def test_client_requires_key(monkeypatch):
    monkeypatch.delenv(gp.KEY_ENV, raising=False)
    with pytest.raises(gp.GarminError):
        gp.Client(opener=make_opener([]))


def test_sync_end_to_end_and_no_secrets_leak():
    seen = []
    c = gp.Client(key="my-secret-key", opener=make_opener(seen))
    out = gp.sync(c, days=28, today=TODAY, sleep_between=0)
    # auth: ApiKey only on the token call, Bearer everywhere else, all GETs over https to one host
    assert seen[0][0] == "POST" and seen[0][2]["Authorization"] == "ApiKey my-secret-key"
    for m, url, h in seen[1:]:
        assert m == "GET" and url.startswith(gp.HOST + "/")
        assert h["Authorization"] == "Bearer " + FAKE_TOKEN
    blob = json.dumps(out)
    for secret in ("my-secret-key", FAKE_TOKEN, "Private Person", "secret"):
        assert secret not in blob
    assert len(out["runs"]) == 1 and out["runs"][0]["type"] == "running"  # cycling dropped
    r = out["runs"][0]
    assert r["mi"] == pytest.approx(3.13, abs=0.01) and r["pace"] == pytest.approx(575, abs=2)
    assert r["splits"] and r["driftPct"] > 2            # HR rose at constant speed
    assert any("zones 4-5" in n for n in r["notes"])   # 47% hard
    assert out["weights"][-1]["lb"] == pytest.approx(150.0, abs=0.1)
    assert out["vo2max"][-1]["v"] == 41.2
    assert out["readiness"]["score"] is not None and out["readiness"]["level"] in ("ready", "moderate", "low")


def test_incremental_sync_reuses_old_days():
    seen = []
    c = gp.Client(key="k", opener=make_opener(seen))
    first = gp.sync(c, days=28, today=TODAY, sleep_between=0)
    seen.clear()
    gp.sync(c, days=28, today=TODAY, sleep_between=0, prev=first, refresh_days=3)
    daily = [u for _, u, _ in seen if "usersummary/daily" in u]
    assert len(daily) == 4  # only the last 3 days + today


def test_one_failing_endpoint_becomes_a_warning():
    c = gp.Client(key="k", opener=make_opener([], fail=("/weight-service",)))
    out = gp.sync(c, days=7, today=TODAY, sleep_between=0)
    assert out["weights"] == [] and any("weight" in w for w in out["warnings"])
    assert all("k" != w for w in out["warnings"])


def test_readiness_flags_bad_night():
    base = [{"d": f"2026-11-{i:02d}", "hrv": 50 + (i % 3), "rhr": 55, "sleepH": 7.5, "sleepScore": 80, "bbWake": 80}
            for i in range(1, 29)]
    good = gp.readiness(base + [{"d": "2026-12-01", "hrv": 51, "rhr": 55, "sleepH": 8, "sleepScore": 85, "bbWake": 85}])
    bad = gp.readiness(base + [{"d": "2026-12-01", "hrv": 38, "rhr": 63, "sleepH": 4.5, "sleepScore": 45, "bbWake": 25}])
    assert good["level"] == "ready" and bad["level"] == "low" and bad["score"] < good["score"] - 30


def test_details_handles_missing_data():
    assert gp.analyze_details(None) == {}
    assert gp.analyze_details({"metricDescriptors": [], "activityDetailMetrics": []}) == {}


def test_rejects_bad_path():
    c = gp.Client(key="k", opener=make_opener([]))
    with pytest.raises(ValueError):
        c.get("/../evil")
    with pytest.raises(ValueError):
        c.get("https://evil.example/x")
