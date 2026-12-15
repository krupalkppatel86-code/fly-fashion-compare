from datetime import date, timedelta

import pytest

from coach import analytics as an
from coach import config, demo, garmin_sync, planner, service
from coach.nutrition import build_nutrition
from coach.storage import Store

TODAY = date(2026, 12, 9)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "t.db")


def run(day: date, miles: float, pace_min: float = 10.0, hr: float = 145):
    return {"activity_id": f"{day}-{miles}", "day": day.isoformat(), "start_local": f"{day} 07:00:00",
            "type_key": "running", "name": "Run", "distance_m": miles * config.M_PER_MI,
            "duration_s": miles * pace_min * 60, "avg_hr": hr}


PROFILE = dict(age=34, sex="male", height_in=68, weight_lb=150, goal_weight_lb=142,
               weekly_miles=15, long_run_miles=6, runs_per_week=4, first_marathon=True)


# ---------------------------------------------------------------- VDOT
def test_vdot_matches_daniels_tables():
    assert an.vdot_from_race(5000, 20 * 60) == pytest.approx(49.8, abs=0.3)
    assert an.vdot_from_race(config.FULL_MARATHON_M, 3 * 3600) == pytest.approx(53.5, abs=0.5)


def test_race_time_roundtrip():
    t = an.race_time_for_vdot(45, config.FULL_MARATHON_M)
    assert an.vdot_from_race(config.FULL_MARATHON_M, t) == pytest.approx(45, abs=0.01)


def test_paces_are_ordered():
    p = an.training_paces(45)
    assert p["Strides / reps"][0] < p["Interval (VO2max)"][0] < p["Threshold (tempo)"][0] \
        < p["Race pace"][0] < p["Easy / long"][0]


# ---------------------------------------------------------------- plan
def test_plan_spans_to_race_day_and_peaks_before_taper():
    acts = [run(TODAY - timedelta(days=d), 4 if d % 7 else 7) for d in range(1, 29) if d % 7 in (0, 2, 4, 5)]
    p = planner.build_plan(PROFILE, acts, [], [], [], None, TODAY)
    assert p.weeks[0].start == "2026-12-07"
    assert p.weeks[-1].sessions[-1].day == config.RACE_DATE.isoformat()
    assert p.weeks[-1].sessions[-1].kind == "race"
    longs = [w.long_run for w in p.weeks[:-1]]
    assert max(longs) == 12          # first half: long runs top out at 12 mi
    assert p.weeks[-1].long_run == 13.1 and p.weeks[-1].sessions[-1].miles == 13.1
    assert [w.phase for w in p.weeks[-2:]] == ["Taper", "Race"]
    # longest run two weeks out, not back-to-back with another 12
    assert p.weeks[-3].long_run == 12 and p.weeks[-4].long_run < 12
    assert max(w.miles for w in p.weeks[:-1]) <= 26   # peak about 25 mi/week
    assert p.weeks[-1].miles - 13.1 <= 8          # race week: about 7 mi of easy running + the race
    # vs. the biggest week so far, growth is never more than ~10-15% (cutback weeks don't reset the base)
    miles = [w.miles for w in p.weeks[:-2]]
    for i in range(1, len(miles)):
        prev = max(miles[:i])
        assert miles[i] <= max(prev * 1.15, prev + 3), (prev, miles[i])


def test_missed_week_holds_progression():
    acts = [run(TODAY - timedelta(days=d), 5) for d in range(8, 36, 2)]  # ran until last week, then stopped
    hist = [{"week_start": "2026-11-30", "planned_miles": 20.0}]
    normal = planner.build_plan(PROFILE, acts, [], [], [], None, TODAY)
    missed = planner.build_plan(PROFILE, acts, [], [], hist, None, TODAY)
    assert missed.weeks[0].miles < normal.weeks[0].miles
    assert any("Progression held" in a for a in missed.adjustments)


def test_pain_triggers_recovery_week():
    acts = [run(TODAY - timedelta(days=d), 5) for d in range(1, 29, 2)]
    pain = [{"day": TODAY.isoformat(), "pain": 1, "pain_note": "left shin"}]
    ok = planner.build_plan(PROFILE, acts, [], [], [], None, TODAY)
    hurt = planner.build_plan(PROFILE, acts, [], pain, [], None, TODAY)
    assert hurt.weeks[0].miles <= ok.weeks[0].miles * 0.7
    assert not any(s.kind == "quality" for s in hurt.weeks[0].sessions)
    assert any("pain" in a for a in hurt.adjustments)


def test_no_data_uses_stated_baseline():
    p = planner.build_plan(PROFILE, [], [], [], [], None, TODAY)
    assert "No Garmin runs yet" in p.adjustments[0]
    assert 10 <= p.weeks[0].miles <= 20


# ---------------------------------------------------------------- weight & fuel
def test_weight_trend_smooths_and_rate_is_negative_when_losing():
    series = [((TODAY - timedelta(days=30 - i)).isoformat(), 152 - i * 0.08 + (0.8 if i % 3 == 0 else 0)) for i in range(30)]
    tr = an.weight_trend(series)
    assert an.weekly_rate(tr) < 0


def test_nutrition_fuels_long_runs_and_respects_floor():
    n = build_nutrition(PROFILE, [{"day": TODAY.isoformat(), "weight_lb": 150}], [], [], "Base", TODAY, long_miles=14)
    t = n.targets
    long_key = next(k for k in t if k.startswith("Long"))
    assert t[long_key]["kcal"] > t["Workout day"]["kcal"] > t["Rest / strength day"]["kcal"]
    bmr = an.bmr_mifflin(150, 68, 34, "male")
    assert t["Rest / strength day"]["kcal"] >= bmr * 1.1 - 10
    assert n.target_rate <= 0.75
    assert build_nutrition(PROFILE, [], [], [], "Taper", TODAY).target_rate == 0


# ---------------------------------------------------------------- storage + service
def test_service_freezes_week_and_reports(store):
    demo.seed(store, today=TODAY)
    s = service.load(store, TODAY)
    assert store.plan_history()[0]["week_start"] == "2026-12-07"
    md = service.coach_report(s, TODAY)
    assert "Jersey City Half Marathon" in md and "This week" in md


# ---------------------------------------------------------------- garmin sync with a fake client
class FakeGarmin:
    def get_activities_by_date(self, a, b):
        return [{"activityId": 1, "startTimeLocal": f"{b} 06:30:00", "activityType": {"typeKey": "running"},
                 "distance": 8046.7, "duration": 2900, "movingDuration": 2880, "averageHR": 148}]

    def get_body_composition(self, a, b):
        return {"dateWeightList": [{"calendarDate": b, "weight": 68039.0, "bodyFat": 18.2}]}

    def get_user_summary(self, d):
        return {"restingHeartRate": 52, "totalSteps": 9000, "averageStressLevel": -1}

    def get_sleep_data(self, d):
        return {"dailySleepDTO": {"sleepTimeSeconds": 27000, "sleepScores": {"overall": {"value": 81}}}}

    def get_hrv_data(self, d):
        raise RuntimeError("device has no HRV")  # must not break the sync

    def get_training_readiness(self, d):
        return [{"score": 72}]

    def get_max_metrics(self, d):
        return [{"generic": {"vo2MaxPreciseValue": 47.3}}]

    def get_race_predictions(self):
        return {"timeHalfMarathon": 7000}

    def get_training_status(self, d):
        return {}

    def get_lactate_threshold(self):
        return None


def test_sync_maps_garmin_payloads(store, monkeypatch):
    monkeypatch.setattr(garmin_sync.time, "sleep", lambda s: None)
    counts = garmin_sync.sync(FakeGarmin(), store, days=2)
    assert counts["activities"] == 1 and counts["weigh_ins"] == 1
    d = store.daily()[-1]
    assert d["weight_lb"] == pytest.approx(150.0, abs=0.1)
    assert d["sleep_hours"] == 7.5 and d["training_readiness"] == 72 and d["vo2max"] == 47.3
    assert d["stress_avg"] is None and d["hrv_last_night"] is None
    assert store.snapshot("race_predictions") == {"timeHalfMarathon": 7000}
    a = store.activities()[0]
    assert a["type_key"] == "running" and a["duration_s"] == 2880


# ---------------------------------------------------------------- security
def test_unknown_columns_are_rejected(store):
    with pytest.raises(ValueError):
        store.save_checkin("2026-12-09", **{"weight_lb) VALUES(1); DROP TABLE checkins;--": 1})
    with pytest.raises(ValueError):
        store.upsert_activities([{"activity_id": "1", "evil; DROP TABLE x": 1}])
    # malicious *values* are stored as plain text, never executed
    store.save_checkin("2026-12-09", notes="'); DROP TABLE checkins;--")
    assert store.checkins()[0]["notes"] == "'); DROP TABLE checkins;--"


def test_database_is_private(tmp_path):
    import stat
    s = Store(tmp_path / "private" / "c.db")
    assert stat.S_IMODE(s.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(s.path.parent.stat().st_mode) == 0o700
