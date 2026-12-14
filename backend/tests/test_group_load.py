"""负荷模型、分段 TRIMP、HRSS / Volume Load 双轨、7:28 EWMA ACWR 与 load-series 回归测试。"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.adapters.garmin import GarminAdapter
from app.api.data import SERIES_DEFAULT_DAYS, SERIES_MAX_DAYS, get_load_series
from app.db.models import AcwrRow, TrainingLoadRow
from app.domain import load as load_mod
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
from app.domain.load import acwr as acwr_mod
from app.domain.load import hr_mod
from app.domain.load import sports as sports_mod
from app.domain.load import standardize as std_mod
from app.domain.load.running_metrics import analyze_running_dynamics
from app.domain.load.sports import running as run_mod
from app.domain.load.sports import strength as str_mod
from app.domain.load.types import VS_INSUFFICIENT, VS_UNREGISTERED, VS_VERIFIED, AcwrState, RawLoad
from app.domain.risk import RiskInput
from app.domain.risk import evaluate as evaluate_risk
from app.domain.strength import exercises
from app.domain.strength.notes import load_moves
from app.domain.training_profile import TrainingProfile
from app.errors import AppError
from app.schemas.domain import StandardDaily, TrainingLoad
from app.schemas.enums import ErrorCode
from app.services import report_service
from app.storage import raw_store
from app.storage.activity_source import load_laps
from app.storage.derived_store import upsert_load
from app.storage.standard_store import upsert_standard
from tests.conftest import make_settings, mem_session

D = dt.date(2026, 10, 14)
MAX_HR, REST_HR = 180, 52
APP_DIR = Path(__file__).resolve().parents[1] / "app"


def _act(aid: str, sport: str, dur: float | None = 3600, hr: int | None = 150, **kw) -> dict:
    d: dict = {"activityId": aid, "activityType": {"typeKey": sport}, **kw}
    if dur is not None:
        d["duration"] = dur
    if hr is not None:
        d["averageHR"] = hr
    return d


def _run(aid: str, mins: float, hr: int) -> dict:
    return _act(aid, "running", mins * 60, hr)


def _ex(cat: str, sub: str = "", sets=3, reps=10, vol=0, dur=60000.0, **kw) -> dict:
    return {"category": cat, "subCategory": sub, "sets": sets,
        "reps": reps, "volume": vol, "duration": dur, **kw}


def _sact(aid: str, ex_sets: list[dict]) -> dict:
    return {"activityId": aid,
        "activityType": {"typeKey": "strength_training"}, "summarizedExerciseSets": ex_sets}


def _lap(sec: float, hr: int) -> dict:
    return {"total_timer_time": sec, "avg_heart_rate": hr}


def _ratio(hr: int) -> float:
    return (hr - REST_HR) / (MAX_HR - REST_HR)


def _trimp(mins: float, r: float) -> float:
    return mins * r * 0.64 * math.exp(1.92 * r)


def _tl(day: dt.date, comb: float = 18.0, sp: dict | None = None, **kw) -> TrainingLoad:
    by = {"running": 13.0, "strength_training": 5.0} if sp is None else sp
    return TrainingLoad(date=day, by_sport=by, combined=comb, method="mixed", **kw)


def _seed_loads(sess: Session, end: dt.date, days: int, skip: set[dt.date] | None = None) -> None:
    for i in range(days):
        day = end - dt.timedelta(days=days - 1 - i)
        if not skip or day not in skip:
            upsert_load(sess, _tl(day))
    sess.commit()


def _seed_std(sess: Session, start: dt.date, days: int) -> None:
    for i in range(days):
        upsert_standard(sess, StandardDaily(
                date=start + dt.timedelta(days=i), resting_heart_rate=50, max_heart_rate=180,
                hrv_last_night_avg=60.0, sleep_duration_sec=8 * 3600, steps=8000,
                body_battery_wake=70))


def _series(sess: Session, **kw) -> dict:
    return get_load_series(session=sess, **kw)  # type: ignore[arg-type]


def test_hr_zones_and_running_trimp() -> None:
    assert (hr_mod.MAX_HR, hr_mod.REST_HR_BASELINE) == (180, 52)
    zones = hr_mod.build_zones(180, 52)
    assert [z.name for z in zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    assert (zones[0].low_bpm, zones[-1].high_bpm) == (116, 180)
    assert all(a.high_bpm == b.low_bpm for a, b in zip(zones, zones[1:], strict=False))
    assert all(isinstance(z.low_bpm, int) and z.low_bpm <= z.high_bpm for z in zones)
    assert hr_mod.hrr_ratio(None) is None
    assert (hr_mod.hrr_ratio(52), hr_mod.hrr_ratio(180), hr_mod.hrr_ratio(250)) == (0.0, 1.0, 1.0)
    low, mid, high = run_mod.trimp(60, 0.5), run_mod.trimp(60, 0.7), run_mod.trimp(60, 0.9)
    assert low < mid < high and high / low > 3
    no_hr = run_mod.compute(_act("1", "running", dur=1800, hr=None))
    assert "not_computable" in no_hr.inputs and std_mod.standardize(no_hr).computed is False
    assert "not_computable" in run_mod.compute(_act("2", "running", dur=None, hr=150)).inputs


@pytest.mark.parametrize(("ex_sets", "bw", "tonnage", "key", "val"),
    [([_ex("CURL", "DUMBBELL_BICEPS_CURL", 3, 10, 120000, 100000)], 70.0, 120.0, None, None),
        ([_ex("SQUAT", "", 3, 30, 0, 60000)], 70.0, 1470.0, None, None),
        ([_ex("SQUAT", "", 3, 10, 0, 60000)], 70.0, 490.0, None, None),
        ([_ex("PLANK", "PLANK", 3, 0, 0, 120000)], 70.0, 1400.0, "isometric_sec_per_rep", 3.0),
        ([_ex("SUSPENSION", "PULL_UP", 3, 6, 0, 75000.0)], 69.0, 1035.0, "not_computable", None),
        ([_ex("BENCH_PRESS", "DUMBBELL_FLOOR_PRESS", 4, 36, 288000, 208879.0),
                _ex("DEADLIFT", "ROMANIAN_DEADLIFT", 4, 32, 128000, 182559.0)],
            69.0, 416.0, "unknown_exercises", None)])
def test_strength_computations(ex_sets, bw, tonnage, key, val) -> None:
    raw = str_mod.compute(_sact("s", ex_sets), body_weight_kg=bw)
    assert raw.inputs["tonnage"] == pytest.approx(tonnage, rel=0.01) and raw.value > 0
    if key is not None:
        assert (not raw.inputs.get(key)) if val is None else (raw.inputs[key] == val)


def test_strength_edge_cases_and_moves_dict() -> None:
    moves = load_moves()
    assert moves["BENCH_PRESS/DUMBBELL_FLOOR_PRESS"] == "哑铃地板卧推"
    assert moves["DEADLIFT/ROMANIAN_DEADLIFT"] == "罗马尼亚硬拉"
    assert moves["SUSPENSION/PULL_UP"] == "悬吊引体向上"
    unk = str_mod.compute(_sact("s4", [_ex("NEW_MOVE", "SOMETHING")]), body_weight_kg=70.0)
    assert "NEW_MOVE/SOMETHING" in [u["key"] for u in unk.inputs.get("unknown_exercises", [])]
    nc = str(unk.inputs.get("not_computable") or "")
    assert unk.value == 0.0 and "含未登记动作" in nc and "缺少体重" not in nc
    ex2 = [_ex("SQUAT"), _ex("CURL", "DUMBBELL_BICEPS_CURL", 3, 10, 120000, 100000)]
    no_bw = str_mod.compute(_sact("s5", ex2), body_weight_kg=None)
    assert no_bw.inputs["tonnage"] == pytest.approx(120.0) and no_bw.value > 0
    assert no_bw.inputs.get("not_computable")
    warm = str_mod.compute(_sact("s6", [_ex("WARM_UP", "STRETCH_QUAD", 3, 0)]), body_weight_kg=70.0)
    assert warm.value == 0.0 and warm.inputs["excluded_sets"] == 3


def test_standardize_aggregation_tiers_and_verification() -> None:
    std = std_mod.standardize
    s50 = std(RawLoad("a", "running", 65.0, "hrr_min", "bt"), reference=130.0)
    assert s50.computed is True and s50.score == pytest.approx(50.0)
    over = std(RawLoad("a", "running", 260.0, "hrr_min", "bt"), reference=130.0)
    assert over.score > 100 and "参考负荷" in over.reason
    tiny = std(RawLoad("a", "running", 0.05, "hrr_min", "bt"), reference=130.0)
    assert tiny.computed is True and tiny.display == 1
    nc = std(RawLoad("a", "running", 0.0, "hrr_min", "bt", {"not_computable": "缺平均心率"}))
    assert nc.computed is False and nc.display == 0
    d2 = load_mod.compute_day([_run("1", 30, 150), _run("2", 30, 150)], D, body_weight_kg=70.0)
    assert len(d2.contributions) == 2
    assert d2.total == pytest.approx(sum(c.score for c in d2.contributions), rel=1e-6)
    assert d2.by_sport["running"] == pytest.approx(d2.total, rel=1e-6)
    multi = load_mod.compute_day(
        [_run("1", 40, 150), _sact("2", [_ex("SQUAT")])], D, body_weight_kg=70.0)
    assert multi.by_sport["running"] > 0 and (multi.strength_volume_load_kg or 0) > 0
    assert multi.total == pytest.approx(sum(multi.by_sport.values()), rel=1e-6)
    multi_cal = load_mod.compute_day(
        [_run("1", 40, 150), _sact("2", [_ex("SQUAT")])], D,
        body_weight_kg=70.0, vl_to_hrss_k=0.005)
    assert set(multi_cal.by_sport) == {"running", "strength_training"}
    ign_acts = [_act("w", "walking", 3600, 100), _act("m", "meditation", 1800, 70)]
    ign = load_mod.compute_day(ign_acts, D, body_weight_kg=70.0)
    assert ign.total == 0.0 and len(ign.not_computable) == 2
    assert load_mod.SPORT_TIERS["running"] == "counted"
    tiers = [("running", "counted"), ("walking", "record_only"), ("meditation", "excluded"),
        ("breathwork", "excluded"), ("skiroing", "record_only")]
    assert all(load_mod.sport_tier(sp) == t for sp, t in tiers)
    verifs = [("running", VS_VERIFIED), ("strength_training", VS_INSUFFICIENT),
        ("hiking", VS_INSUFFICIENT), ("skiing", VS_UNREGISTERED)]
    assert all(sports_mod.verification_for(sp)[0] == vs for sp, vs in verifs)
    acts = [_run("r1", 60, 150), _act("h1", "hiking", 3600, 110), _act("w1", "walking", 3600, 100)]
    daily = load_mod.compute_day(acts, D)
    assert daily.total > 0 and daily.unverified_sports == {"hiking": VS_INSUFFICIENT}
    assert "running" not in daily.unverified_sports and "walking" not in daily.unverified_sports
    hk = [c for c in daily.contributions if c.sport == "hiking"][0]
    assert hk.computed and hk.verification_status == VS_INSUFFICIENT and hk.verification_note
    dumped = daily.to_dict()
    assert dumped["unverified_sports"] == {"hiking": VS_INSUFFICIENT}
    hk_d = [c for c in dumped["activities"] if c["sport"] == "hiking"][0]
    assert hk_d["verification_status"] == VS_INSUFFICIENT


@pytest.mark.parametrize(("ratio", "zone"),
    [(0.79, "undertraining"), (0.80, "sweet_spot"), (1.30, "sweet_spot"),
        (1.31, "caution"), (1.49, "caution"), (1.50, "yellow_flag"),
        (1.99, "yellow_flag"), (2.00, "red_flag"), (None, "not_available")])
def test_acwr_zone_boundaries(ratio: float | None, zone: str) -> None:
    v = 1.0 if ratio is not None else 0.0
    assert AcwrState(D, v, v, ratio).zone == zone


def test_ewma_acwr_and_ctl_floor() -> None:
    assert acwr_mod.alpha(7) == pytest.approx(0.25) and acwr_mod.alpha(42) == pytest.approx(2 / 43)
    d0, d1 = D - dt.timedelta(days=2), D - dt.timedelta(days=1)
    ser = acwr_mod.ewma_series({D: 50.0, d0: 50.0}, d0, D, acwr_mod.ACUTE_DAYS)
    exp_d1 = 50.0 * (1 - acwr_mod.alpha(acwr_mod.ACUTE_DAYS))
    assert ser[d1] == pytest.approx(exp_d1) and ser[d1] < ser[d0]
    empty = load_mod.acwr_for({}, D)
    assert empty.ratio is None and empty.sufficient is False and "不可计算" in empty.note
    steady = load_mod.acwr_for(
        {D - dt.timedelta(days=i): 40.0 for i in range(acwr_mod.CHRONIC_CTL_DAYS)}, D)
    assert steady.ratio == pytest.approx(1.0, abs=0.05)
    few = load_mod.acwr_for({D - dt.timedelta(days=i * 7): 100.0 for i in range(4)}, D)
    assert few.sufficient is False and few.ratio is not None
    rng = load_mod.acwr_range(
        {D - dt.timedelta(days=i): 30.0 for i in range(30)}, D - dt.timedelta(days=6), D)
    assert len(rng) == 7 and D - dt.timedelta(days=6) in rng and D in rng
    st, nxt = dt.date(2026, 1, 1), dt.date(2026, 1, 2)
    day1 = acwr_mod.acwr_series({st: 20.0, nxt: 40.0}, st, nxt)[nxt]
    assert day1.chronic_ewma == pytest.approx((2 / 43) * 40 + (41 / 43) * 20, abs=1e-6)
    assert day1.acute_ewma == pytest.approx(0.25 * 40 + 0.75 * 20, abs=1e-6)
    assert day1.chronic_28d_ewma == pytest.approx((2 / 29) * 40 + (27 / 29) * 20, abs=1e-6)
    low = acwr_mod.acwr_series({st: 4.0}, st, st)[st]
    assert low.ratio == 4.0 / acwr_mod.CTL_FLOOR and low.acwr_uncertain is True


def test_v3_load_spec_dual_track_hrss_vl_foster_and_legacy_cleanup() -> None:
    assert not (APP_DIR / "adapters" / "tredict.py").exists()
    assert not (APP_DIR / "storage" / "tredict_store.py").exists()
    m_txt = (APP_DIR / "db" / "models.py").read_text(encoding="utf-8")
    assert all(t not in m_txt for t in ("TredictActivityRow", "TredictGeneratedRow", "ctl_28d"))
    a_txt = (APP_DIR / "domain" / "load" / "acwr.py").read_text(encoding="utf-8")
    assert "CHRONIC_ACWR_DAYS = 28" in a_txt and acwr_mod.CHRONIC_CTL_DAYS == 42
    s_txt = (APP_DIR / "domain" / "load" / "standardize.py").read_text(encoding="utf-8")
    assert "60_000.0" not in s_txt and "22556.8" not in s_txt
    assert std_mod.DEFAULT_REFERENCE == 100.0
    assert load_mod.METHOD_DUAL_TRACK == "dual_track_hrss_vl_v3"
    r_lt = run_mod.compute(_act("lt", "running", 3600, 162), max_hr=180, rest_hr=52, lthr_bpm=162)
    assert r_lt.value == 100.0
    for lthr_arg, hr_val in [(162, 162), (None, hr_mod.cold_start_lthr(180, 52))]:
        recs = [{"t": s, "hr": hr_val} for s in range(3601)]
        tr = run_mod.compute_second_trimp(recs, max_hr=180, rest_hr=52, sex="male")
        assert tr is not None
        sc = run_mod.hrss_from_trimp(tr[0], max_hr=180, rest_hr=52, lthr_bpm=lthr_arg, sex="male")
        assert abs(sc - 100.0) <= 0.1
    iv = [{"t": t, "hr": 115 if t < 1800 else 171, "speed": 3.0, "distance": float(t * 3)}
        for t in range(3600)]
    res = run_mod.compute_hrss_rtss(
        iv, max_hr=180, rest_hr=52, lthr_bpm=162, sport="running", duration_sec=3600, avg_hr=143)
    assert res["data_quality"] == "per_second" and res["trimp_sec"] > run_mod.trimp(60.0, 91 / 128)
    dyn_r = [
        {"t": t, "hr": 140 if t < 1500 else 148, "speed": 3.0, "cadence": 88, "distance": t * 3.0}
        for t in range(3000)]
    assert analyze_running_dynamics(dyn_r, sport="indoor_cardio") is None
    assert analyze_running_dynamics(dyn_r, sport="strength_training") is None
    dyn = analyze_running_dynamics(dyn_r, sport="running", body_weight_kg=70.0)
    assert dyn is not None and dyn["ef"] > 0 and dyn["cadence_avg"] == 176.0
    e_row = {"ROW/DUMBBELL_ROW": 118.0}
    h_row = [_ex("ROW", "DUMBBELL_ROW", 5, 25, 2_500_000, maxWeight=100_000, rir=0)]
    l_row = [_ex("ROW", "DUMBBELL_ROW", 5, 50, 2_500_000, maxWeight=50_000, rir=5)]
    vh, dh = exercises.compute_volume_load(h_row, 70.0, e1rm_map=e_row)
    vl, _ = exercises.compute_volume_load(l_row, 70.0, e1rm_map=e_row)
    assert vh == pytest.approx(2500.0) and vl == pytest.approx(2500.0)
    assert dh["pattern_sets"].get("horizontal_pull") == 5.0
    # 未标定时保留独立吨位轨（score=0），标定后按 vl_to_hrss_k 映射
    s_uncal = std_mod.standardize(RawLoad("h", "strength_training", vh, "kg", "f"))
    assert s_uncal.computed is True and s_uncal.score == 0.0
    s_cal = std_mod.standardize(
        RawLoad("h", "strength_training", vh, "kg", "f"), vl_to_hrss_k=0.01
    )
    assert s_cal.score == pytest.approx(25.0)
    e_bp = {"BENCH_PRESS/DUMBBELL_FLOOR_PRESS": 35.3}
    hs = [_ex("BENCH_PRESS", "DUMBBELL_FLOOR_PRESS", 3, 10, 300_000, 120_000, rir=1.0)]
    h2, dh2 = exercises.compute_volume_load(hs, 70.0, e1rm_map=e_bp)
    assert dh2["tonnage"] == 300.0 and h2 == 300.0 and dh2["effective_hard_sets"]
    d_str = load_mod.compute_day(
        [_sact("sh", hs)], dt.date(2026, 12, 6), body_weight_kg=70.0, e1rm_map=e_bp)
    assert (d_str.strength_volume_load_kg or 0.0) == 300.0
    wavy, _ = acwr_mod.foster_monotony_strain([60, 45, 0, 70, 0, 45, 55])
    flat, strain = acwr_mod.foster_monotony_strain([40.0] * 7)
    assert wavy <= 1.55 and flat >= 2.0 and strain >= 560.0
    v = evaluate_daily_adjustment(CoachRuleInput(
            on_date=dt.date(2026, 10, 26), acwr=1.1, atl=35.0, ctl=32.0, tsb=-3.0, monotony_7d=flat
        ), TrainingProfile(),
    )
    assert v.decision is CoachDecision.DOWNGRADE and any("Monotony" in r for r in v.reasons)
    rk = evaluate_risk(RiskInput(
            on_date=dt.date(2026, 10, 26), acwr_ratio=1.1, tsb=-3.0, monotony_7d=flat,
            sleep_score=80, body_battery_morning=75))
    assert "P2-MONOTONY" in rk.triggered_rules and rk.evidence["monotony_7d"] == flat


def test_recompute_all_history_idempotent(tmp_path: Path) -> None:
    import scripts.recompute_all_history as recompute_mod
    raw_dir = tmp_path / "raw" / "garmin" / "activities"
    raw_dir.mkdir(parents=True)
    for ds, aid, dur, hr in [
        ("2026-10-01", 1001, 2400.0, 140.0), ("2026-10-03", 1002, 1800.0, 135.0)]:
        row = [{"activityId": aid, "startTimeLocal": f"{ds} 07:00:00",
            "activityType": {"typeKey": "running"}, "duration": dur, "averageHR": hr}]
        (raw_dir / f"{ds}.json").write_text(json.dumps(row), encoding="utf-8")
    settings = make_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.db_path}")
    SQLModel.metadata.create_all(engine)

    def _snap(sess: Session) -> tuple[list, list]:
        loads = [(r.date, r.combined) for r in sess.exec(select(TrainingLoadRow)).all()]
        rows = sess.exec(select(AcwrRow).order_by(AcwrRow.date)).all()  # type: ignore[arg-type]
        acwr = [
            (r.date, r.ctl_42d, r.atl_7d, r.tsb_42d, r.acwr_42d, r.monotony_7d, r.weekly_strain)
            for r in rows]
        return loads, acwr
    with Session(engine) as sess:
        s1 = recompute_mod.recompute_all_history(sess, settings, full_rebuild=True)
        l1, a1 = _snap(sess)
        s2 = recompute_mod.recompute_all_history(sess, settings, full_rebuild=True)
        l2, a2 = _snap(sess)
    assert s1 == s2 and l1 == l2 and a1 == a2 and len(a1) == 3


def test_load_series_and_daily_report_wiring(db_session: Session, test_settings, monkeypatch):
    out = _series(db_session, start=None, end=None)
    today = dt.date.today()
    assert out["start"] == (today - dt.timedelta(days=SERIES_DEFAULT_DAYS - 1)).isoformat()
    assert out["end"] == today.isoformat() and len(out["days"]) == SERIES_DEFAULT_DAYS
    bad_spans = [
        (today - dt.timedelta(days=SERIES_MAX_DAYS + 1), today), (D, D - dt.timedelta(days=1))]
    for st, en in bad_spans:
        with pytest.raises(AppError) as exc:
            _series(db_session, start=st, end=en)
        assert exc.value.code == ErrorCode.VALIDATION
    hr = out["hr_params"]
    assert (hr["max_hr"], hr["rest_hr"], hr["method"], len(hr["zones"])) == (180, 52, "karvonen", 5)
    assert out["reference_loads"]["(default)"] == 100.0
    assert "strength_training" not in out["reference_loads"]
    with mem_session() as s:
        emp = _series(s, start=D, end=D + dt.timedelta(days=1))
        assert all(d["acwr"] is None and d["acwr_state"] == "not_available" for d in emp["days"])
        _seed_loads(s, D, 10)
        assert "有效负荷日" in _series(s, start=D, end=D)["days"][0]["acwr_note"]
    with mem_session() as s:
        _seed_loads(s, D, 60, skip={D - dt.timedelta(days=3), D - dt.timedelta(days=2)})
        days = {d["date"]: d for d in _series(s, start=D - dt.timedelta(days=6), end=D)["days"]}
        assert len(days) == 7 and days[D.isoformat()]["total"] == pytest.approx(18.0)
        for rd in (D - dt.timedelta(days=3), D - dt.timedelta(days=2)):
            assert days[rd.isoformat()]["total"] == 0.0 and days[rd.isoformat()]["by_sport"] == {}
        snap = report_service.refresh_acwr(s, D)
        assert snap and snap.ratio
        assert days[D.isoformat()]["acwr"] == pytest.approx(round(snap.ratio, 3))
        assert days[D.isoformat()]["acwr_state"] == "sweet_spot"
        nc_item = {"activity_id": "x1", "sport": "strength_training",
            "reason": "缺少组数/次数信息", "computed": False}
        upsert_load(s, _tl(D + dt.timedelta(days=1), 0.0, {}, not_computable=[nc_item]))
        upsert_load(s, _tl(D + dt.timedelta(days=2), 33.0, {"hiking": 33.0},
                unverified_sports={"hiking": "insufficient"}))
        upsert_load(s, _tl(D + dt.timedelta(days=3), 18.0, {"running": 18.0}))
        s.commit()
        ds = _series(s, start=D + dt.timedelta(days=1), end=D + dt.timedelta(days=3))["days"]
        assert ds[0]["total"] == 0.0 and ds[0]["not_computable"][0]["reason"] == "缺少组数/次数信息"
        assert ds[1]["unverified_sports"] == {"hiking": "insufficient"}
        assert ds[2]["unverified_sports"] == {}
    with mem_session() as s:
        tgt, end = dt.date(2026, 10, 2), dt.date(2026, 10, 26)
        for i in range(200):
            day = end - dt.timedelta(days=199 - i)
            v = 40.0 if i % 9 == 0 else 6.0
            upsert_load(s, _tl(day, v, {"running": v}))
        s.commit()
        s_days = _series(s, start=tgt - dt.timedelta(days=27), end=end)["days"]
        l_days = _series(s, start=tgt - dt.timedelta(days=89), end=end)["days"]
        a_s = next(d for d in s_days if d["date"] == tgt.isoformat())["acwr"]
        a_l = next(d for d in l_days if d["date"] == tgt.isoformat())["acwr"]
        snap2 = report_service.refresh_acwr(s, tgt)
        assert a_s is not None and a_s == a_l and snap2 and snap2.ratio
        assert a_s == pytest.approx(round(snap2.ratio, 3))

    def _one_run(_x, dataset: str, _day: dt.date):
        if dataset == "activities":
            return [{"activityType": {"typeKey": "running"}, "duration": 1800, "averageHR": 140}]
        return None
    monkeypatch.setattr(GarminAdapter, "read_raw", _one_run)
    ad = GarminAdapter(test_settings)
    sd = StandardDaily(date=D, resting_heart_rate=50, max_heart_rate=180)
    dl = ad.standardize_activities(D, sd)
    exp_r = run_mod.hrss_from_trimp(_trimp(30, _ratio(140)))
    assert len(dl.contributions) == 1 and dl.contributions[0].sport == "running"
    assert dl.contributions[0].raw == pytest.approx(exp_r, rel=0.02)
    assert dl.total == pytest.approx(dl.contributions[0].score, rel=1e-6)
    monkeypatch.setattr(GarminAdapter, "read_raw", lambda _s, _ds, _d: [])
    em = ad.standardize_activities(D, StandardDaily(date=D))
    assert em.total == 0.0 and em.contributions == ()
    start = D - dt.timedelta(days=30)
    with mem_session() as s:
        _seed_std(s, start, 31)
        monkeypatch.setattr(raw_store, "read_raw_json", _one_run)
        rep = None
        for i in range(31):
            rep = report_service.generate_daily(s, start + dt.timedelta(days=i), test_settings)
        # 恒定负荷下 42d EWMA 冷启动期慢性未完全收敛，ratio 落在甜蜜点附近
        assert rep and rep.load and rep.load.method == "dual_track_hrss_vl_v3"
        assert rep.load.combined > 0
        assert rep.acwr and rep.acwr.ratio and 0.9 <= rep.acwr.ratio <= 1.3
    with mem_session() as s:
        _seed_std(s, start, 31)
        monkeypatch.setattr(raw_store, "read_raw_json", lambda _r, _ds, _d: None)
        rep0 = report_service.generate_daily(s, D, test_settings)
        assert rep0.load is None and rep0.acwr is None
        assert any("ACWR" in x for x in rep0.limitations)


@pytest.mark.parametrize("bad_laps", [[_lap(1800, 150)], [], None,
        [_lap(1800, 140), {"total_timer_time": 1800}], [_lap(1800, 140), {"avg_heart_rate": 170}],
    ])
def test_segmented_trimp_fallbacks(bad_laps) -> None:
    assert run_mod._lap_trimp(bad_laps, max_hr=MAX_HR, rest_hr=REST_HR) is None


def test_segmented_trimp_jensen_compute_and_laps(tmp_path: Path) -> None:
    laps = [_lap(1800, 140), _lap(1800, 170)]
    got = run_mod._lap_trimp(laps, max_hr=MAX_HR, rest_hr=REST_HR)
    assert got is not None
    val, ratios, mins = got
    exp = _trimp(30, _ratio(140)) + _trimp(30, _ratio(170))
    assert val == pytest.approx(exp, rel=1e-9) and mins == 60 and val >= _trimp(mins, _ratio(155))
    assert ratios == [round(_ratio(140), 4), round(_ratio(170), 4)]
    act = _act("1", "running", 3600, 155)
    whole = run_mod.compute(act, max_hr=MAX_HR, rest_hr=REST_HR)
    seg = run_mod.compute(act, max_hr=MAX_HR, rest_hr=REST_HR, laps=laps)
    assert seg.value >= whole.value and seg.inputs["segments"] == 2 and seg.inputs["segmented"]
    assert "not_computable" not in seg.inputs and "segmented" not in whole.inputs
    w_hrss = run_mod.hrss_from_trimp(_trimp(60, _ratio(155)), max_hr=MAX_HR, rest_hr=REST_HR)
    assert whole.value == pytest.approx(w_hrss, rel=1e-9)
    one = run_mod.compute(act, max_hr=MAX_HR, rest_hr=REST_HR, laps=[_lap(3600, 155)])
    assert "segmented" not in one.inputs
    dl = load_mod.compute_day(
        [act], dt.date(2026, 10, 20), max_hr=MAX_HR, rest_hr=REST_HR, laps_by_activity={"1": laps}
    )
    s_hrss = run_mod.hrss_from_trimp(exp, max_hr=MAX_HR, rest_hr=REST_HR)
    assert dl.contributions[0].raw == pytest.approx(s_hrss, rel=1e-9)
    p = tmp_path / "fit_jsonl" / "42.jsonl.gz"
    p.parent.mkdir(parents=True)
    with gzip.open(p, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"m": "record", "d": {"heart_rate": 120}}) + "\n")
        f.write(json.dumps({"m": "lap", "d": _lap(600, 150)}) + "\nnot-json\n")
        f.write(json.dumps({"m": "lap", "d": _lap(600, 160)}) + "\n")
    assert [x["avg_heart_rate"] for x in load_laps(tmp_path, "42")] == [150, 160]
    assert load_laps(tmp_path, "nope") == []


def test_recompute_all_history_persists_dual_track_acwr_and_matches_live(tmp_path: Path) -> None:
    """recompute_all_history 完整落库双轨 ACWR 字段且与 refresh_acwr / load_series 一致。"""
    import scripts.recompute_all_history as recompute_mod
    from app.services.load_service import build_load_series
    from app.services.reports.daily_load import refresh_acwr

    raw_dir = tmp_path / "raw" / "garmin" / "activities"
    raw_dir.mkdir(parents=True)
    base_d = dt.date(2026, 11, 1)
    for i in range(14):
        d = base_d + dt.timedelta(days=i)
        acts: list[dict] = []
        if i % 2 == 0:
            acts.append({
                "activityId": 2000 + i,
                "startTimeLocal": f"{d.isoformat()} 07:00:00",
                "activityType": {"typeKey": "running"},
                "duration": 2400.0,
                "averageHR": 145.0,
            })
        if i % 3 == 0:
            acts.append({
                "activityId": 3000 + i,
                "startTimeLocal": f"{d.isoformat()} 18:00:00",
                "activityType": {"typeKey": "strength_training"},
                "duration": 2100.0,
                "averageHR": 118.0,
                "summarizedExerciseSets": [
                    {"category": "SQUAT", "subCategory": "GOBLET_SQUAT",
                     "sets": 4, "reps": 40, "volume": 480000.0},
                ],
            })
        if acts:
            (raw_dir / f"{d.isoformat()}.json").write_text(json.dumps(acts), encoding="utf-8")

    settings = make_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.db_path}")
    SQLModel.metadata.create_all(engine)

    last_d = base_d + dt.timedelta(days=13)
    with Session(engine) as sess:
        for i in range(14):
            d = base_d + dt.timedelta(days=i)
            upsert_standard(sess, StandardDaily(
                date=d, resting_heart_rate=50, hrv_last_night_avg=68.0,
                hrv_status="BALANCED", sleep_duration_sec=27000, sleep_score=84,
                body_battery_morning=82, weight_kg=66.0,
            ))
        sess.commit()
        report_service.generate_daily(sess, last_d, settings)

        summary = recompute_mod.recompute_all_history(
            sess, settings, full_rebuild=True, include_reports=True,
        )
        assert summary.get("errors_count") == 0

        persisted = sess.exec(select(AcwrRow).where(AcwrRow.date == last_d)).first()
        assert persisted is not None
        assert persisted.acwr_version == "3.0.0"
        assert persisted.aerobic_acwr_28d is not None
        assert persisted.strength_acwr_28d is not None
        assert persisted.combined_acwr_28d is not None
        assert persisted.strength_volume_7d_kg is not None and persisted.strength_volume_7d_kg > 0
        assert persisted.strength_volume_28d_ewma is not None

        live_snap = refresh_acwr(sess, last_d)
        assert live_snap is not None
        assert persisted.aerobic_acwr_28d == live_snap.aerobic_acwr_28d
        assert persisted.strength_acwr_28d == live_snap.strength_acwr_28d
        assert persisted.combined_acwr_28d == live_snap.combined_acwr_28d
        assert persisted.strength_volume_7d_kg == live_snap.strength_volume_7d_kg

        series = build_load_series(sess, start=last_d, end=last_d)
        day_item = series["days"][0]
        assert persisted.aerobic_acwr_28d == pytest.approx(day_item["aerobic_acwr_28d"], abs=1e-3)
        assert persisted.strength_acwr_28d == pytest.approx(day_item["strength_acwr_28d"], abs=1e-3)
        assert persisted.combined_acwr_28d == pytest.approx(day_item["combined_acwr_28d"], abs=1e-3)
        assert persisted.strength_volume_7d_kg == pytest.approx(
            day_item["strength_volume_7d_kg"], abs=0.1
        )
