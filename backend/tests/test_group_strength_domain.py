"""力量 notes/评估/目录/肌群/器材、心率五区、基线、质量、校准、阶段二域与版本回归测试。"""

from __future__ import annotations

import datetime as dt
import inspect
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api import data as data_api
from app.api.data import _STANDARD_FIELDS, get_load_series, get_series, get_standard_detail
from app.config import Settings
from app.db.models import AcwrRow, DailyReportRow, StandardDailyRow
from app.domain import equipment, verify
from app.domain import rule_registry as rr
from app.domain.algo_version import ACWR_VERSION, LOAD_VERSION, algo_versions
from app.domain.baseline import (
    METRIC_POLICIES,
    MIN_SAMPLES,
    compute,
    compute_all,
    from_dailies,
    policy_for,
    threshold_high,
    threshold_low,
    window_values,
    with_thresholds,
)
from app.domain.calibration import CalibrationReport, OverrideError, build_candidate_rules
from app.domain.environment_rules import ConstraintKind, evaluate_environment
from app.domain.load import SPORT_TIERS, sports
from app.domain.load.hr_zones import summarize
from app.domain.load.types import VS_INSUFFICIENT, VS_UNREGISTERED, VS_VERIFIED
from app.domain.quality import grade, may_generate_plan
from app.domain.rule_registry import BASELINE_SIGMA_MULTIPLIER
from app.domain.season_policy import Season, build_season_policy, infer_season
from app.domain.standard_fields import DB_FIELDS, GARMIN_TO_DB, STANDARD_FIELDS
from app.domain.strength import assessment as sa
from app.domain.strength import catalog, exercises, muscles
from app.domain.strength import notes as notes_mod
from app.domain.training import (
    build_hr_series,
    build_segments,
    build_strength_timeline,
    format_pace,
    style_of,
    template_of,
    training_effect,
)
from app.errors import AppError
from app.main import app
from app.schemas.domain import AcwrSnapshot, DataConflict, RawDailyRef, StandardDaily
from app.schemas.enums import (
    ConflictResolution,
    ConflictSeverity,
    ErrorCode,
    QualityGrade,
    QualityLevel,
)
from app.services import report_service
from app.services.calibration_service import calibrate
from app.services.training_service import _collect_exercise_details
from app.storage import raw_store
from app.storage.derived_store import upsert_acwr
from app.storage.standard_store import upsert_standard
from tests.conftest import mem_session

D = dt.date(2026, 10, 14)
D20 = dt.date(2026, 10, 20)
MOVES = {"LUNGE/SIDE_LUNGE": "侧弓步",
    "LUNGE/": "弓箭步", "CURL/DUMBBELL_BICEPS_CURL": "哑铃弯举", "PLANK/": "平板支撑"}
CORR: dict = {"excludeSubs": ["HIP_STABILITY/HIP_CIRCLES"],
    "singleSide": ["LUNGE/"], "activities": {}}
DUMBBELLS = [2.5, 3.0, 4.0, 5.5, 6.5, 7.0, 8.0, 9.5]


def _nset(cat: str, sub: str, reps: float, sets: int = 1, w: float = 0.0, dur: float = 0.0) -> dict:
    return {"category": cat, "subCategory": sub, "reps": reps,
        "sets": sets, "duration": dur, "maxWeight": w}


def _fit(cat: str, reps: list[float], start: str | None = None, weight: float = 0.0) -> list[dict]:
    c = cat.lower()
    return [{"set_type": "active", "category": [c, c],
            "category_subtype": [0, 0], "repetitions": r, "duration": 0.0, "weight": weight,
            "start_time": start}
        for r in reps]


# ============================================================
# P8 力量 notes 生成器
# ============================================================
@pytest.mark.parametrize(
    ("v", "want"), [(4.0, "4"), (4.5, "4.5"), (0.0, "0"), (10, "10"), (2.25, "2.25")])
def test_js_number(v: float, want: str) -> None:
    assert notes_mod.js_number(v) == want


@pytest.mark.parametrize(("v", "want"), [(30.5, 31), (30.4, 30), (0.5, 1), (1.5, 2), (2.5, 3)])
def test_js_round_half_up(v: float, want: int) -> None:
    assert notes_mod.js_round(v) == want


@pytest.mark.parametrize(
    ("v", "want"), [(8.0, "8"), (7.5, "7.5"), (1.125, "1.13"), (2.675, "2.67"), (0.005, "0.01")])
def test_js_fixed_number(v: float, want: str) -> None:
    assert notes_mod.js_fixed_number(v, 2) == want


@pytest.mark.parametrize(("vals", "unit", "single", "want"),
    [([10, 10, 10, 10], "次", False, "10次 × 4组"),
        ([10], "次", False, "10次"), ([9, 9, 9, 5], "次", False, "9 / 9 / 9 / 5 次"),
        ([8, 8, 8, 8], "次", True, "8次/侧 × 2组"), ([6, 8], "次", True, "6次/侧 8次/侧"),
        ([30, 30, 30], "s", False, "30s × 3组")])
def test_fmt_per_set(vals, unit, single, want) -> None:
    assert notes_mod.fmt_per_set(vals, unit, single) == want


def test_strength_notes_decode_groups_rules_fallback_and_data() -> None:
    assert round(1.125, 2) == 1.12 and notes_mod.js_fixed_number(1.125, 2) == "1.13"
    assert notes_mod.decode_sub("warm_up", 13) == "NECK_ROTATIONS"
    assert notes_mod.decode_sub("lunge", 0) == "OVERHEAD_LUNGE"
    assert notes_mod.decode_sub("no_such_category", 1) == ""
    assert notes_mod.decode_sub(None, 1) == "" and notes_mod.decode_sub("warm_up", None) == ""
    assert notes_mod.prettify("SIDE_LYING_LEG_RAISE") == "side lying leg raise"
    assert notes_mod.prettify(None) == ""
    rows = _fit("LUNGE", [10, 8], start="2026-10-15T09:20:00+00:00")
    rows.append({"set_type": "rest", "category": ["lunge", "lunge"],
            "category_subtype": [0, 0], "repetitions": 0, "duration": 60.0, "weight": 0.0,
            "start_time": "2026-10-15T09:19:00+00:00"})
    grps = notes_mod.fit_groups(rows)
    assert list(grps) == ["LUNGE/OVERHEAD_LUNGE"]
    assert [x["reps"] for x in grps["LUNGE/OVERHEAD_LUNGE"]["sets"]] == [10.0, 8.0]
    exp_ts = dt.datetime(2026, 10, 15, 9, 20, tzinfo=dt.UTC).timestamp()
    assert grps["LUNGE/OVERHEAD_LUNGE"]["start"] == pytest.approx(exp_ts)
    assert notes_mod.fit_groups(_fit(
        "LUNGE", [10]))["LUNGE/OVERHEAD_LUNGE"]["start"] == float("inf")
    bn = notes_mod.build_strength_notes
    h = notes_mod.NOTES_HEADER
    assert bn("1", [], [], moves=MOVES, corrections=CORR) == ""
    assert bn("1", None, None, moves=MOVES, corrections=CORR) == ""
    assert bn("1", [_nset("WARM_UP", "STRETCH_CALF", 0), _nset("LUNGE", "SIDE_LUNGE", 10, 3)], [],
        moves=MOVES, corrections=CORR) == h + "侧弓步 共10次（3组，缺逐组明细）"
    assert bn(
        "1", [_nset("HIP_STABILITY", "HIP_CIRCLES", 10, 2)], [], moves=MOVES, corrections=CORR
    ) == ""
    c_ex = {**CORR, "activities": {"9": {"exclude": ["LUNGE/SIDE_LUNGE"]}}}
    assert bn("9", [_nset("LUNGE", "SIDE_LUNGE", 10, 2)], [], moves=MOVES, corrections=c_ex) == ""
    c_ov = {**CORR, "activities": {"9": {"moves": {"LUNGE/SIDE_LUNGE": "自定义：侧向弓步 3 组"}}}}
    assert bn("9", [_nset("LUNGE", "SIDE_LUNGE", 10, 3)], [], moves=MOVES, corrections=c_ov
    ) == h + "自定义：侧向弓步 3 组"
    assert bn("1", [_nset("LUNGE", "SIDE_LUNGE", 10, 3, 8000)], [], moves=MOVES, corrections=CORR
    ).endswith("@8kg")
    assert bn("1", [_nset("LUNGE", "SIDE_LUNGE", 10, 3, 7500)], [], moves=MOVES, corrections=CORR
    ).endswith("@7.5kg")
    assert bn("1", [_nset("LUNGE", "SIDE_LUNGE", 10, 3)], _fit("LUNGE", [10, 10, 8]), moves=MOVES,
        corrections=CORR) == h + "侧弓步 10 / 10 / 8 次"
    assert bn("1", [_nset("LUNGE", "SIDE_LUNGE", 10, 2)], _fit("LUNGE", [10, 10], weight=12.0),
        moves=MOVES, corrections=CORR) == h + "侧弓步 10次 × 2组 @12kg"
    assert bn("1", [_nset("PLANK", "", 0, 4, 0, 30500.0)], [], moves=MOVES, corrections=CORR
    ) == h + "平板支撑 共31s（4组，缺逐组明细）"
    assert bn("1", [_nset("LUNGE", "", 10, 2)], [], moves=MOVES, corrections=CORR
    ) == h + "弓箭步 共10次（2组，缺逐组明细）"
    s_two = [_nset("LUNGE", "SIDE_LUNGE", 10, 1), _nset("CURL", "DUMBBELL_BICEPS_CURL", 8, 1)]
    f_one = _fit("LUNGE", [10], start="2026-10-15T10:00:00+00:00")
    exp_two = h + "侧弓步 10次；哑铃弯举 共8次（1组，缺逐组明细）"
    assert bn("1", s_two, f_one, moves=MOVES, corrections=CORR) == exp_two
    f_both = f_one + _fit("CURL", [8], start="2026-10-15T11:00:00+00:00")
    assert bn("1", list(reversed(s_two)), f_both, moves=MOVES, corrections=CORR
    ) == h + "侧弓步 10次；哑铃弯举 8次"
    assert notes_mod.truncate_notes("力量明细：abc", 5) == "力量明细："
    assert notes_mod.truncate_notes("abc", 10) == "abc"
    # 无 FIT 兜底不伪造每组次数 / 单侧次数
    n_pl = bn(
        "1", [_nset("PLANK", "WIDE_STANCE_PLANK_WITH_OPPOSITE_ARM_AND_LEG_LIFT", 60, 3)], [],
        moves=MOVES, corrections=CORR)
    assert "共60次（3组，缺逐组明细）" in n_pl and "60次 × 3组" not in n_pl
    n_nd = bn("1", [_nset("CURL", "DUMBBELL_FLY", 23, 3, 8000
        ), _nset("CURL", "DUMBBELL_BICEPS_CURL", 70, 6, 4000)], [], moves=MOVES, corrections=CORR)
    assert "共23次（3组，缺逐组明细） @8kg" in n_nd and "共70次（6组，缺逐组明细） @4kg" in n_nd
    assert all(bad not in n_nd for bad in ("× 3组", "× 6组", "7.67", "11.67"))
    n_ss = bn("1", [_nset("LUNGE", "SIDE_LUNGE", 60, 3)], [], moves=MOVES, corrections=CORR)
    assert "共60次（3组，缺逐组明细）" in n_ss and "/侧" not in n_ss
    src = inspect.getsource(notes_mod)
    assert "缺逐组明细" in src and 'f"{js_number(reps)}次 × {js_number(n_sets)}组"' not in src
    assert 'f"{js_number(seconds)}s × {js_number(n_sets)}组"' not in src
    moves, corr = notes_mod.load_moves(), notes_mod.load_corrections()
    fp = notes_mod.data_fingerprints()
    assert len(moves) > 50 and "LUNGE/SIDE_LUNGE" in moves
    assert "excludeSubs" in corr and "singleSide" in corr
    assert set(fp) == {"moves_zh.json", "corrections.json"}
    assert all(len(v) == 16 for v in fp.values())


# ============================================================
# v4.0 力量评估、动作目录、肌群与器材
# ============================================================
def test_strength_assessment_equipment_and_e1rm_load() -> None:
    v, err = sa.estimate_e1rm(16.0, 8, rir=2.0, is_compound=True)
    assert err is None and v is not None and v > 16.0
    assert sa.estimate_e1rm(8.0, 10, rir=2.0, is_compound=True) == (None, "reps_too_high_for_e1rm")
    assert sa.estimate_e1rm(10.0, 8, is_compound=False) == (None, "isolation_excluded")
    allo = sa.allometric_strength(100.0, 70.0)
    assert allo is not None and abs(allo - (100.0 / (70.0**0.67))) < 0.01
    assert sa.check_bilateral_asymmetry(100.0, 95.0)["level"] == "normal"
    assert sa.check_bilateral_asymmetry(100.0, 95.0)["warning"] is False
    assert sa.check_bilateral_asymmetry(100.0, 88.0)["level"] == "warning"
    assert sa.check_bilateral_asymmetry(100.0, 88.0)["warning"] is True
    assert sa.check_bilateral_asymmetry(100.0, 80.0)["level"] == "high"
    assert sa.check_bilateral_asymmetry(100.0, 80.0)["warning"] is True
    pool = sa.evaluate_muscular_endurance_pool(
        {"pushups_reps": 26, "plank_sec": 95, "dead_hang_sec": 45, "wall_sit_sec": 80}, age=40,
        sex="male")
    assert pool["measured_count"] == 4 and pool["items"]["pushups_reps"]["grade"] == "good"
    assert pool["items"]["dead_hang_sec"]["grade"] == "good"
    es = sa.cohen_rhea_es(40.0, 44.5, 4.0)
    assert es["magnitude"] == "moderate" and es["direction"] == "improved"
    bm = sa.evaluate_field_benchmarks({"cooper_12min_m": 2550, "lthr_bpm": 164,
            "pullup_stage": 1, "dead_hang_sec": 42,
            "sit_and_reach_cm": 6.0, "ankle_dorsiflexion_cm": 11.0}, age=40,
        sex="male", body_weight_kg=70.0)
    assert bm["aerobic"]["vo2max_field"] is not None
    assert bm["flexibility"]["sit_and_reach_cm"]["grade"] == "good"
    assert equipment.next_pullup_stage(1, hang_sec=42)["promote"] is True
    assert equipment.next_pullup_stage(1, hang_sec=42)["next_stage"] == 2
    st2 = equipment.next_pullup_stage(2, neg_eccentric_sec=5.0)
    assert st2["promote"] is False and st2["next_stage"] == 2
    ladder = equipment.rep_ladder_step(12, 5.5, tuple(DUMBBELLS))
    assert (ladder["action"], ladder["target_load_kg"], ladder["target_reps"]
    ) == ("increase_weight", 6.5, 8)
    s_def = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s_def.dumbbell_is_pair is True and s_def.dumbbell_weights_kg == DUMBBELLS
    pair_t = equipment.describe(DUMBBELLS, is_pair=True)
    assert "成对" in pair_t and "2.5/3/4/5.5/6.5/7/8/9.5" in pair_t and "×2" in pair_t
    sing_t = equipment.describe(DUMBBELLS, is_pair=False)
    assert "单只" in sing_t and "×2" not in sing_t
    assert equipment.snap_load_kg(4.2, DUMBBELLS) == 4.0
    assert equipment.snap_load_kg(9.0, DUMBBELLS) == 9.5
    assert equipment.snap_load_kg(1.0, DUMBBELLS) == 2.5 and equipment.snap_load_kg(5.0, []) == 5.0
    assert equipment.pair_total_kg(6.5, is_pair=True) == 13.0
    assert equipment.pair_total_kg(6.5, is_pair=False) == 6.5

    def _tot(key: str, raw: float, bw: float = 65.0) -> float:
        ext, inc_bw, bw_f = exercises.effective_e1rm_load(key, raw, body_weight_kg=bw)
        assert ext is not None
        return round(ext + (bw * bw_f if inc_bw else 0.0), 2)
    assert _tot("BENCH_PRESS/DUMBBELL_FLOOR_PRESS", 8.0) == 8.0
    assert _tot("DEADLIFT/ROMANIAN_DEADLIFT", 4.0) == 4.0 and _tot("ROW/DUMBBELL_ROW", 8.0) == 8.0
    assert _tot("SHOULDER_PRESS/OVERHEAD_DUMBBELL_PRESS", 6.5) == 6.5
    assert _tot("SQUAT/WEIGHTED_SQUAT", 4.0) == 49.5 and _tot("SQUAT/GOBLET_SQUAT", 8.0) == 53.5
    assert exercises.effective_e1rm_load(
        {"mode": "machine", "e1rm_weight_multiplier": 2.0}, 4.0, 65.0) == (8.0, False, 0.0)
    sq_v, sq_d = exercises.compute_volume_load(
        [{"category": "SQUAT", "subCategory": "SQUAT", "volume": 0, "reps": 48, "sets": 4}], 70.0)
    assert sq_v > 0 and sq_d["counted_sets"] == 4
    assert exercises.entry("PUSH_UP/INCLINE_PUSH_UP")["tier"] == "counted"
    assert exercises.entry("PUSH_UP/INCLINE_PUSH_UP")["bw_factor"] == 0.45
    assert exercises.entry("TRICEPS_EXTENSION/RECLINING_TRICEPS_PRESS")["tier"] == "counted"
    assert exercises.entry("TRICEPS_EXTENSION/RECLINING_TRICEPS_PRESS")["mode"] == "machine"
    assert exercises.entry("CARDIO/CARDIO_CORE_CRAWL")["tier"] == "excluded"
    assert exercises.entry("SQUAT/OVERHEAD_SQUAT")["tier"] == "excluded"
    iv, idet = exercises.compute_volume_load([{
            "category": "BENCH_PRESS", "subCategory": "DUMBBELL_FLOOR_PRESS", "volume": 80000.0,
            "reps": 10, "sets": 1}], 65.0)
    assert iv > 0 and idet["tonnage"] == 80.0


def test_exercise_catalog_api_and_muscles(tmp_path: Path, monkeypatch) -> None:
    stats = catalog.catalog_stats()
    assert stats["exercises_total"] >= 1530 and stats["with_detail"] >= 150
    det = catalog.lookup_detail("PUSH_UP/PUSH_UP", user_moves=notes_mod.load_moves())
    assert det and det["name_zh"] == "俯卧撑" and det["has_detail"] and len(det["steps"]) >= 1
    assert det["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"
    assert any(m["code"] == "CHEST" for m in det["primary_muscles"])
    um = {"SQUAT/GOBLET_SQUAT": "高脚杯深蹲", "SQUAT/": "深蹲"}
    assert catalog.resolve_name_zh("SQUAT/GOBLET_SQUAT", um) == "高脚杯深蹲"
    assert catalog.resolve_name_zh("SQUAT/OVERHEAD_SQUAT", um) == "过顶深蹲"
    assert catalog.resolve_name_zh("SQUAT/", um) == "深蹲"
    rt = tmp_path / "rt_catalog"
    rt.mkdir(parents=True)
    future_ts = (dt.datetime.now(dt.UTC) + dt.timedelta(days=30)).isoformat()
    (rt / "garmin_exercise_catalog.json").write_text(json.dumps({"_version": "2.0",
                "_updated_at": future_ts, "_source": "test_runtime",
                "stats": {"exercises_total": 1, "with_detail": 1},
                "category_zh": {"TEST_CAT": "测试类"}, "exercises": {
                    "TEST_CAT/NEW_MOVE": {"key": "TEST_CAT/NEW_MOVE",
                        "name_zh": "测试新动作", "name_en": "New Move",
                        "workout_types": ["strength"], "primary_muscles": ["CHEST"],
                        "secondary_muscles": [], "equipments": ["DUMBBELL"],
                        "equipments_zh": ["哑铃"], "has_detail": True,
                        "difficulty": "中级", "description": "测试描述",
                        "steps": ["第一步"], "tips": ["注意核心"],
                        "image_file": None, "garmin_url": "https://example.com"}},
            }), encoding="utf-8")
    monkeypatch.setenv("EXERCISE_CATALOG_DIR", str(rt))
    catalog.reload_cache()
    try:
        nd = catalog.lookup_detail("TEST_CAT/NEW_MOVE")
        assert nd and nd["name_zh"] == "测试新动作" and nd["equipments_zh"] == ["哑铃"]
        assert nd["steps"] == ["第一步"]
    finally:
        monkeypatch.delenv("EXERCISE_CATALOG_DIR", raising=False)
        catalog.reload_cache()
    api_dir = tmp_path / "api_catalog"
    (api_dir / "images").mkdir(parents=True)
    (api_dir / "images" / "PUSH_UP__PUSH_UP.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    monkeypatch.setenv("EXERCISE_CATALOG_DIR", str(api_dir))
    catalog.reload_cache()
    muscles.reload_cache()
    try:
        with TestClient(app) as client:
            r = client.get("/api/exercises/detail", params={"key": "PUSH_UP/PUSH_UP"})
            assert r.status_code == 200 and r.json()["name_zh"] == "俯卧撑"
            assert r.json()["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"
            ri = client.get("/api/exercises/images/PUSH_UP__PUSH_UP.jpg")
            assert ri.status_code == 200 and ri.headers["content-type"].startswith("image/jpeg")
            assert client.get("/api/exercises/images/..%2Fsecret.jpg").status_code in (
                400, 404, 422)
            assert client.get("/api/exercises/images/bad-name.png").status_code == 400
    finally:
        monkeypatch.delenv("EXERCISE_CATALOG_DIR", raising=False)
        catalog.reload_cache()
        muscles.reload_cache()
    ex_d = _collect_exercise_details([
            {"kind": "exercise", "key": "PUSH_UP/PUSH_UP", "name_zh": "俯卧撑"},
            {"kind": "rest", "duration_sec": 30}], {"summarizedExerciseSets": [
            {"category": "BENCH_PRESS", "subCategory": "DUMBBELL_FLOOR_PRESS"},
            {"category": "PUSH_UP", "subCategory": "PUSH_UP"}]})
    assert ex_d["PUSH_UP/PUSH_UP"]["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"
    assert ex_d["BENCH_PRESS/DUMBBELL_FLOOR_PRESS"]["name_zh"] == "哑铃地板卧推"
    h_ex = muscles.lookup("BENCH_PRESS/DUMBBELL_BENCH_PRESS")
    assert [m.code for m in h_ex.primary] == ["CHEST"]
    assert [m.code for m in h_ex.secondary] == ["SHOULDERS", "TRICEPS"]
    assert h_ex.source == "exercise"
    h_sq = muscles.lookup("SQUAT/")
    assert [m.code for m in h_sq.primary] == ["QUADS", "GLUTES"]
    assert [m.code for m in h_sq.secondary] == ["HAMSTRINGS"] and h_sq.source == "category"
    h_wu = muscles.lookup("WARM_UP/")
    assert h_wu.primary == () and h_wu.secondary == () and h_wu.source == "none"
    h_su = muscles.lookup("SUSPENSION/")
    assert [m.code for m in h_su.primary] == ["LATS", "TRAPS"]
    assert [m.code for m in h_su.secondary] == ["BICEPS", "FOREARM", "SHOULDERS"]
    assert h_su.source == "category"
    h_dt = muscles.lookup("PLANK/WEIGHTED_SIDE_PLANK_LIFT")
    assert [m.code for m in h_dt.primary] == ["OBLIQUES"]
    assert [m.code for m in h_dt.secondary] == [
        "ABS", "GLUTES", "SHOULDERS", "LOWER_BACK", "ADDUCTORS", "ABDUCTORS"]
    h_rt = muscles.lookup("CORE/RUSSIAN_TWIST")
    assert [(m.code, m.zh, m.en) for m in h_rt.primary] == [("OBLIQUES", "腹斜肌", "obliques")]
    assert [(m.zh, m.en) for m in h_rt.secondary] == [("腹直肌", "abs"), ("髋屈肌", "hip flexors")]
    off_m = muscles.official_muscles()
    assert len(off_m) == 17 and all(m.zh and m.en == m.en.lower() for m in off_m)
    agg = muscles.aggregate([
        ("BENCH_PRESS/DUMBBELL_BENCH_PRESS", "哑铃卧推"), ("CORE/RUSSIAN_TWIST", "俄罗斯转体"),
        ("WARM_UP/", "热身")])
    assert [(r.muscle.code, r.primary_moves, r.secondary_moves) for r in agg] == [
        ("CHEST", ("哑铃卧推",), ()), ("SHOULDERS", (), ("哑铃卧推",)),
        ("TRICEPS", (), ("哑铃卧推",)), ("OBLIQUES", ("俄罗斯转体",), ()),
        ("ABS", (), ("俄罗斯转体",)), ("HIPS", (), ("俄罗斯转体",))]


# ============================================================
# 心率五区、基线引擎、数据质量、阈值校准、阶段二纯域
# ============================================================
def test_hr_zones_quality_season_and_environment() -> None:
    st = summarize([120, 135, 148, 160, 175])
    assert [z.name for z in st.zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    assert [z.seconds for z in st.zones] == [1, 1, 1, 1, 1] and st.counted_seconds == 5
    pl = summarize([120, 125, 135, 115, None, None]).to_dict()
    assert pl["zones"] == [{"name": "Z1", "low_bpm": 116, "high_bpm": 129, "seconds": 2},
        {"name": "Z2", "low_bpm": 129, "high_bpm": 142, "seconds": 1},
        {"name": "Z3", "low_bpm": 142, "high_bpm": 154, "seconds": 0},
        {"name": "Z4", "low_bpm": 154, "high_bpm": 167, "seconds": 0},
        {"name": "Z5", "low_bpm": 167, "high_bpm": 180, "seconds": 0}]
    assert (pl["counted_seconds"], pl["below_zone_seconds"], pl["missing_seconds"]) == (3, 1, 2)
    b_st = summarize([116, 129, 130, 142, 143, 154, 155, 167, 168, 180, 181])
    assert [z.seconds for z in b_st.zones] == [2, 2, 2, 2, 3]
    assert [(z.low_bpm, z.high_bpm
    ) for z in b_st.zones] == [(116, 129), (129, 142), (142, 154), (154, 167), (167, 180)]
    bd = b_st.to_dict()
    assert (bd["method"], bd["max_hr"], bd["rest_hr"]) == ("karvonen", 180, 52)
    q_ok = grade(D, QualityLevel.REPORT, {"resting_heart_rate", "sleep_duration_sec"})
    assert q_ok.grade == QualityGrade.OK and q_ok.missing == [] and may_generate_plan(q_ok)
    q_pt = grade(D, QualityLevel.REPORT, {"resting_heart_rate"})
    assert q_pt.grade == QualityGrade.PARTIAL and q_pt.missing == ["sleep_duration_sec"]
    q_in = grade(D, QualityLevel.ADJUSTMENT, set())
    assert q_in.grade == QualityGrade.INSUFFICIENT and not may_generate_plan(q_in)
    c_sf = DataConflict(metric="resting_heart_rate",
        values=[{"source": "garmin", "value": 50}, {"source": "other", "value": 70}],
        severity=ConflictSeverity.AFFECTS_SAFETY, resolution=ConflictResolution.BLOCKED)
    q_cf = grade(
        D, QualityLevel.REPORT, {"resting_heart_rate", "sleep_duration_sec"}, conflicts=[c_sf])
    assert q_cf.grade == QualityGrade.INSUFFICIENT and not may_generate_plan(q_cf)
    assert any("关键冲突" in n for n in q_cf.notes)
    q_hr = grade(D, QualityLevel.HIGH_RISK, {"resting_heart_rate", "hrv_last_night_avg"})
    assert q_hr.grade == QualityGrade.PARTIAL and "sleep_duration_sec" in q_hr.missing
    assert infer_season(dt.date(2026, 4, 1)) == Season.SPRING
    assert infer_season(dt.date(2026, 7, 1)) == Season.SUMMER
    assert infer_season(dt.date(2026, 10, 1)) == Season.AUTUMN
    assert infer_season(dt.date(2026, 1, 1)) == Season.WINTER
    assert infer_season(dt.date(2026, 12, 31)) == Season.WINTER
    assert infer_season(dt.date(2026, 7, 1), override=Season.WINTER) == Season.WINTER
    valid_g = {"cardio", "fatLossMuscle", "flexibility", "muscleEndurance", "maxStrength"}
    for m in range(1, 13):
        p = build_season_policy(dt.date(2026, m, 15))
        assert p.season and p.focus and p.rationale and p.version
        assert set(p.long_term_priority) == valid_g and set(p.goal_weights) == valid_g
    pw = build_season_policy(dt.date(2026, 1, 15))
    assert pw.season == Season.WINTER.value and pw.endurance_ratio is None
    assert pw.strength_ratio is None and pw.recovery_ratio is None
    pv = build_season_policy(dt.date(2026, 4, 1), version="season-9.9.9")
    assert pv.version == "season-9.9.9" and pv.season == Season.SPRING.value
    e_r = evaluate_environment(temp_c=20.0, is_rain=True)
    assert e_r.indoor_required
    assert any(c.kind == ConstraintKind.RAIN_SNOW_INDOOR and c.hard for c in e_r.constraints)
    assert evaluate_environment(temp_c=20.0, is_snow=True).indoor_required
    e_c = evaluate_environment(temp_c=4.0)
    assert e_c.indoor_required
    assert any(c.kind == ConstraintKind.TEMP_LOW_INDOOR and c.hard for c in e_c.constraints)
    assert evaluate_environment(temp_c=5.0).indoor_required is False
    e_n = evaluate_environment(temp_c=18.0)
    assert e_n.constraints == () and not e_n.indoor_required and e_n.weather_available
    e_h = evaluate_environment(temp_c=35.0)
    assert not e_h.indoor_required
    assert any(c.kind == ConstraintKind.TEMP_HIGH_ADVISORY and not c.hard for c in e_h.constraints)
    e_u = evaluate_environment(temp_c=None, weather_available=False)
    assert not e_u.weather_available and not e_u.indoor_required
    assert any(c.kind == ConstraintKind.WEATHER_UNAVAILABLE for c in e_u.constraints)


def test_baseline_engine_windows_policies_and_thresholds() -> None:
    b = compute("hrv_last_night_avg", list(range(1, 101)))
    assert b and b.mean == 50.5 and b.p10 < b.mean < b.p90 and b.mature
    b_imm = compute("hrv_last_night_avg", [50.0] * (MIN_SAMPLES - 1))
    assert b_imm and not b_imm.mature and compute("hrv_last_night_avg", []) is None
    assert window_values([StandardDaily(date=D - dt.timedelta(days=40), hrv_last_night_avg=1.0),
            StandardDaily(date=D - dt.timedelta(days=10), hrv_last_night_avg=60.0),
            StandardDaily(date=D - dt.timedelta(days=1), hrv_last_night_avg=64.0),
            StandardDaily(date=D, hrv_last_night_avg=66.0)],
        "hrv_last_night_avg", D, window_days=28) == [60.0, 64.0, 66.0]
    assert window_values([StandardDaily(date=D - dt.timedelta(days=28), hrv_last_night_avg=99.0
        ), StandardDaily(date=D, hrv_last_night_avg=50.0)],
        "hrv_last_night_avg", D, window_days=28) == [50.0]
    dailies = [StandardDaily(
        date=D - dt.timedelta(days=i), hrv_last_night_avg=60.0 + i, resting_heart_rate=50 + i,
        sleep_duration_sec=25000 + i * 100) for i in range(20)]
    br = from_dailies(dailies, "resting_heart_rate", D)
    assert br and br.mature
    assert set(compute_all(dailies, D)) == {
        "hrv_last_night_avg", "resting_heart_rate", "sleep_duration_sec",
        "ln_rmssd", "ln_rmssd_rr_ratio"}
    with pytest.raises(ValueError):
        window_values([], "unknown_metric", D)
    assert set(METRIC_POLICIES) == {
        "hrv_last_night_avg", "resting_heart_rate", "sleep_duration_sec",
        "ln_rmssd", "ln_rmssd_rr_ratio"}
    for m in METRIC_POLICIES:
        assert policy_for(m).window_days == 28 and policy_for(m).full_history is False
    assert window_values([StandardDaily(date=D - dt.timedelta(days=200), resting_heart_rate=40),
            StandardDaily(date=D - dt.timedelta(days=100), resting_heart_rate=44),
            StandardDaily(date=D - dt.timedelta(days=1), resting_heart_rate=52),
            StandardDaily(date=D, resting_heart_rate=56)],
        "resting_heart_rate", D) == [52.0, 56.0]
    assert window_values([StandardDaily(date=D, resting_heart_rate=50),
            StandardDaily(date=D + dt.timedelta(days=1), resting_heart_rate=200),
            StandardDaily(date=D + dt.timedelta(days=5), resting_heart_rate=300)],
        "resting_heart_rate", D) == [50.0]
    b_rhr = from_dailies([
            StandardDaily(date=D - dt.timedelta(days=i), resting_heart_rate=v) for i,
            v in enumerate([46, 48, 50, 52, 54] * 4)], "resting_heart_rate", D)
    assert b_rhr
    assert threshold_high("resting_heart_rate", b_rhr
    ) == b_rhr.mean + BASELINE_SIGMA_MULTIPLIER * b_rhr.std
    assert threshold_low("resting_heart_rate", b_rhr) is None
    b_slp = from_dailies([
            StandardDaily(date=D - dt.timedelta(days=i), sleep_duration_sec=v) for i,
            v in enumerate([20000, 22000, 24000, 26000, 28000] * 4)], "sleep_duration_sec", D)
    assert b_slp
    assert threshold_low("sleep_duration_sec", b_slp
    ) == b_slp.mean - BASELINE_SIGMA_MULTIPLIER * b_slp.std
    assert threshold_high("sleep_duration_sec", b_slp) is None
    b_hrv = compute("hrv_last_night_avg", list(range(40, 81)))
    assert b_hrv
    assert threshold_low("hrv_last_night_avg", b_hrv
    ) == b_hrv.mean - BASELINE_SIGMA_MULTIPLIER * b_hrv.std
    assert threshold_high("hrv_last_night_avg", b_hrv) is None
    b_pure = compute("resting_heart_rate", [50.0] * 20)
    assert b_pure
    b_wt = with_thresholds("resting_heart_rate", b_pure)
    assert b_wt.threshold_high is not None and b_wt.threshold_low is None
    assert b_pure.threshold_high is None
    # 28 天滚动窗口下单日极端值不破坏阈值区分度
    with_out = [24000.0] * 199 + [900.0]
    b_out = from_dailies([
            StandardDaily(date=D - dt.timedelta(days=200 - i), sleep_duration_sec=v) for i,
            v in enumerate(with_out)], "sleep_duration_sec", D)
    thr = threshold_low("sleep_duration_sec", b_out) if b_out else None
    assert thr is not None and 0.5 * 24000 < thr <= 24000.0 and thr > 900.0


def test_calibration_replay_and_validation() -> None:
    before = dict(rr.RULES["P1-LOAD-HRV"].thresholds)
    cand = build_candidate_rules({"P1-LOAD-HRV": {"acwr_high": 1.45}})
    assert cand["P1-LOAD-HRV"].thresholds["acwr_high"] == 1.45
    assert rr.RULES["P1-LOAD-HRV"].thresholds == before
    with pytest.raises(OverrideError, match="P9-NOPE"):
        build_candidate_rules({"P9-NOPE": {"acwr_high": 1.4}})
    with pytest.raises(OverrideError, match="acwr_highh"):
        build_candidate_rules({"P1-LOAD-HRV": {"acwr_highh": 1.4}})

    def _seed_cal(sess: Session, days: list[tuple[dt.date, float, str]]) -> None:
        for day, ratio, hrv in days:
            sess.add(StandardDailyRow(
                date=day, hrv_status=hrv, hrv_last_night_avg=60.0, resting_heart_rate=50,
                sleep_score=80, body_battery_morning=80))
            sess.add(AcwrRow(date=day, atl_7d=ratio * 100, ctl_42d=100.0, acwr_42d=ratio))
            sess.add(DailyReportRow(date=day, payload={"date": day.isoformat(), "version": 1}))
        sess.commit()
    ov = {"P1-LOAD-HRV": {"acwr_high": 1.45}}
    with mem_session() as s:
        r0 = calibrate(s, ov)
        assert isinstance(r0, CalibrationReport) and r0.total == 0 and r0.change_rate == 0.0
    with mem_session() as s:
        _seed_cal(s, [(dt.date(2026, 3, 10), 1.48, "UNBALANCED")])
        r1 = calibrate(s, ov)
        assert r1.total == 1 and r1.changed == 1 and r1.shifts[0].baseline_priority != "P1"
        assert r1.shifts[0].candidate_priority == "P1"
        assert r1.migration_matrix() == {f"{r1.shifts[0].baseline_priority} -> P1": 1}
        d1 = r1.to_dict()
        assert d1["total"] == 1 and d1["changed"] == 1 and d1["overrides"] == ov
        assert d1["shifts"][0]["date"] == "2026-03-10"
        assert set(d1["shifts"][0]) == {"date", "from", "to", "rules"}
    with mem_session() as s:
        _seed_cal(s, [(dt.date(2026, 3, 11), 1.42, "UNBALANCED")])
        r2 = calibrate(s, ov)
        assert r2.total == 1 and r2.changed == 0 and r2.change_rate == 0.0
        assert r2.migration_matrix() == {}
    with mem_session() as s:
        _seed_cal(s, [(dt.date(2026, 3, 10), 1.48, "UNBALANCED"),
                (dt.date(2026, 3, 11), 1.42, "UNBALANCED",
                ), (dt.date(2026, 3, 12), 1.05, "BALANCED")])
        r3 = calibrate(s, ov)
        assert r3.total == 3 and r3.changed == 1
        assert [x.date for x in r3.shifts if x.changed] == [dt.date(2026, 3, 10)]


# ============================================================
# 标准层字段注册表与详情、训练详情纯域、运动验证状态、算法版本
# ============================================================
def test_standard_fields_detail_and_training_domain(db_session: Session) -> None:
    meta = {"id", "date", "source_refs", "created_at"}
    model_cols = {c.name for c in StandardDailyRow.__table__.columns if c.name not in meta}
    assert set(DB_FIELDS) == model_cols and len(DB_FIELDS) == len(set(DB_FIELDS))
    g_keys = [f.garmin_key for f in STANDARD_FIELDS]
    assert len(g_keys) == len(set(g_keys))
    assert all(f.garmin_key and f.db_field for f in STANDARD_FIELDS)
    assert dict(GARMIN_TO_DB) == data_api._STANDARD_FIELDS
    assert verify.STANDARD_DAILY_FIELDS == DB_FIELDS
    assert "sleep_score" in verify.STANDARD_DAILY_FIELDS
    assert "body_battery_morning" in verify.STANDARD_DAILY_FIELDS
    refs = [RawDailyRef(
        source="garmin", dataset=ds, date=D, path=f"garmin/{ds}/{D.isoformat()}.json",
        fetched_at=dt.datetime(2026, 10, 14, 8, 30)) for ds in ("daily_summary", "sleep")]
    upsert_standard(db_session, StandardDaily(
            date=D, resting_heart_rate=48, hrv_last_night_avg=62.5, sleep_duration_sec=7 * 3600,
            weight_kg=69.8, body_battery_wake=38, body_battery_morning=76, sleep_score=77,
            source_refs=refs))
    det = get_standard_detail(day=D, session=db_session)
    assert det.date == D and det.metrics["restingHeartRate"] == 48
    assert det.metrics["hrvLastNightAvg"] == 62.5
    assert det.metrics["weightKg"] == 69.8 and det.metrics["sleepDurationSec"] == 7 * 3600
    assert det.metrics["spo2Avg"] is None
    assert [r.dataset for r in det.source_refs] == ["daily_summary", "sleep"]
    assert det.source_refs[0].path == "garmin/daily_summary/2026-10-14.json"
    assert set(det.metrics) == set(_STANDARD_FIELDS) and len(det.metrics) == 22
    assert {"hrvLowUpper", "hrvBalancedHigh", "hrvStatus", "sleepScore", "bodyBatteryMorning"
    } <= set(det.metrics)
    assert det.metrics["bodyBatteryMorning"] == 76 and det.metrics["bodyBatteryWake"] == 38
    assert det.metrics["sleepScore"] == 77
    assert [p.value for p in get_series(
        metric="bodyBatteryMorning", from_=D, to=D, session=db_session).points] == [76.0]
    assert [p.value for p in get_series(
        metric="bodyBatteryWake", from_=D, to=D, session=db_session).points] == [38.0]
    upsert_standard(db_session, StandardDaily(date=D + dt.timedelta(days=1)))
    assert get_standard_detail(day=D + dt.timedelta(days=1), session=db_session).source_refs == []
    with pytest.raises(AppError) as ei:
        get_standard_detail(day=dt.date(2020, 1, 1), session=db_session)
    assert ei.value.code == ErrorCode.NOT_FOUND
    for sp, tmpl in [("running", "running"), (
            "indoor_cardio", "indoor_cardio"), ("hiit", "hiit"), (
                "strength_training", "strength"), (
                    "lap_swimming", "swimming"), ("walking", "other")]:
        assert template_of(sp) == tmpl
    st_r = style_of("running")
    assert st_r["label"] == "跑步" and st_r["emoji"] == "🏃" and st_r["color"].startswith("#")
    st_u = style_of("future_garmin_sport")
    assert st_u["label"] == "future_garmin_sport" and st_u["template"] == "other"
    assert st_u["color"].startswith("#")
    assert format_pace(10.88) == "10'53\"/km" and format_pace(6.84) == "6'50\"/km"
    assert format_pace(0) is None and format_pace(None) is None
    eff = training_effect({"trainingEffectLabel": "AEROBIC_BASE",
        "aerobicTrainingEffectMessage": "MAINTAINING_AEROBIC_BASE_7",
        "anaerobicTrainingEffectMessage": "NO_ANAEROBIC_BENEFIT_0"})
    assert eff["label"] == "有氧基础"
    assert (eff["aerobic"], eff["anaerobic"]) == ("维持有氧基础", "无无氧收益")
    assert training_effect({}) == {
        "label": "未知", "label_raw": None, "aerobic": None, "anaerobic": None}
    hr_s = build_hr_series([{"timestamp": "2026-11-05T10:00:00+00:00", "heart_rate": 120},
        {"timestamp": "2026-11-05T10:00:01+00:00", "heart_rate": None},
        {"timestamp": "2026-11-05T10:00:02+00:00", "heart_rate": 135}])
    assert [p["hr"] for p in hr_s] == [120, None, 135]
    assert hr_s[0]["t"] == "2026-11-05T10:00:00+00:00"
    segs = build_segments([{
        "intensity": "warmup", "total_timer_time": 300.0, "total_distance": 500.0,
        "avg_heart_rate": 110}, {
            "intensity": "interval", "total_timer_time": 60.0, "total_distance": 250.0,
            "avg_heart_rate": 165}])
    assert [s["label"] for s in segs] == ["热身", "间歇"] and segs[1]["duration_sec"] == 60.0
    assert segs[1]["distance_m"] == 250.0
    tl = build_strength_timeline([{"set_type": "active", "category": [
            "warm_up", "warm_up"], "category_subtype": [17, 17], "duration": 30.0, "weight": 0.0,
            "start_time": "2026-11-05T10:00:00+00:00"},
        {"set_type": "rest", "duration": 45.0, "start_time": "2026-11-05T10:00:30+00:00"},
        {"set_type": "active", "category": ["squat", "squat"], "category_subtype": [
                0, 0], "duration": 40.0, "weight": 4.0, "repetitions": 12,
            "start_time": "2026-11-05T10:01:15+00:00"}])
    assert [s["kind"] for s in tl["segments"]] == ["exercise", "rest", "exercise"]
    assert tl["segments"][1] == {"kind": "rest", "duration_sec": 45}
    assert tl["segments"][2]["weight_kg"] == 4.0
    assert tl["segments"][2]["reps"] == 12 and tl["active_seconds"] == 70.0
    assert tl["rest_seconds"] == 45.0


def test_sport_verification_and_algo_versions(test_settings, monkeypatch) -> None:
    counted = {s for s, t in SPORT_TIERS.items() if t == "counted"}
    for sp in counted:
        st, note = sports.verification_for(sp)
        assert st in {VS_VERIFIED, VS_INSUFFICIENT} and (st == VS_VERIFIED or note)
    u_st, u_n = sports.verification_for("skiroing")
    i_st, i_n = sports.verification_for("hiit")
    assert u_st == VS_UNREGISTERED and i_st == VS_INSUFFICIENT and u_n != i_n
    v = algo_versions()
    assert set(v) == {"load", "acwr", "risk", "quality", "aggregation"}
    assert v["load"] == LOAD_VERSION
    assert all(isinstance(x, str) and x and x != "legacy" for x in v.values())

    def _seed30(sess: Session) -> None:
        for i in range(30):
            upsert_standard(sess, StandardDaily(
                    date=D20 - dt.timedelta(days=i), resting_heart_rate=50, max_heart_rate=180,
                    hrv_last_night_avg=60.0, sleep_duration_sec=8 * 3600, steps=8000,
                    body_battery_wake=70))
        sess.commit()
    with mem_session() as s:
        _seed30(s)
        monkeypatch.setattr(raw_store, "read_raw_json", lambda _r, ds,
            _d: [{"activityType": {"typeKey": "hiking"}, "duration": 3600, "averageHR": 140,
            }] if ds == "activities" else None)
        rep_h = report_service.generate_daily(s, D20, test_settings)
        assert rep_h.load and rep_h.load.by_sport.get("hiking", 0) > 0
        assert rep_h.load.unverified_sports == {"hiking": VS_INSUFFICIENT}
        assert "hiking" in "；".join(rep_h.limitations)
        assert VS_INSUFFICIENT in "；".join(rep_h.limitations)
        row = s.exec(select(DailyReportRow).where(DailyReportRow.date == D20)).first()
        assert row and row.payload["algo_versions"] == v
    with mem_session() as s:
        _seed30(s)
        monkeypatch.setattr(raw_store, "read_raw_json", lambda _r, ds,
            _d: [{"activityType": {"typeKey": "running"}, "duration": 3600, "averageHR": 140,
            }] if ds == "activities" else None)
        rep_r = report_service.generate_daily(s, D20, test_settings)
        assert rep_r.load and rep_r.load.unverified_sports == {}
        assert "不可验证" not in "；".join(rep_r.limitations)
        assert "待验证" not in "；".join(rep_r.limitations)
    with mem_session() as s:
        _seed30(s)
        monkeypatch.setattr(raw_store, "read_raw_json", lambda _r, ds,
            _d: [{"activityType": {"typeKey": "running"}, "duration": 1800, "averageHR": 150},
                {"activityType": {"typeKey": "hiking"}, "duration": 3600, "averageHR": 120,
                }] if ds == "activities" else None)
        rep_2 = report_service.generate_daily(s, D20, test_settings)
        assert rep_2.load and rep_2.load.by_sport.get("running", 0) > 0
        assert rep_2.load.by_sport.get("hiking", 0) > 0
        assert rep_2.load.unverified_sports == {"hiking": VS_INSUFFICIENT}
    with mem_session() as s:
        upsert_acwr(s, AcwrSnapshot(date=D20, ctl_42d=1.0, atl_7d=1.0, acwr_42d=1.0))
        row_a = s.exec(select(AcwrRow).where(AcwrRow.date == D20)).first()
        assert row_a and row_a.acwr_version == ACWR_VERSION
        s.add(AcwrRow(date=D20 + dt.timedelta(days=1), ctl_42d=1.0, atl_7d=1.0, acwr_42d=1.0))
        s.commit()
        row_leg = s.exec(select(AcwrRow).where(AcwrRow.date == D20 + dt.timedelta(days=1))).first()
        assert row_leg and row_leg.acwr_version is None
        assert get_load_series(start=None, end=None, session=s)["algo_versions"] == v


def test_strength_volume_load_calibration_v503() -> None:
    exercises._load.cache_clear()
    # 1. 70 kg 哑铃深蹲 (30 reps × 20 kg 哑铃 = 600 kg 外载 + 1470 kg 自重 = 2070 kg)
    db_squat_sets = [{
        "category": "SQUAT", "subCategory": "DUMBBELL_SQUAT",
        "sets": 3, "reps": 30, "volume": 600000, "duration": 90000.0,
    }]
    bw_squat_sets = [{
        "category": "SQUAT", "subCategory": "SQUAT",
        "sets": 3, "reps": 30, "volume": 0, "duration": 90000.0,
    }]
    db_tonnage, db_detail = exercises.compute_volume_load(db_squat_sets, body_weight_kg=70.0)
    bw_tonnage, _ = exercises.compute_volume_load(bw_squat_sets, body_weight_kg=70.0)
    assert db_tonnage == pytest.approx(2070.0)
    assert bw_tonnage == pytest.approx(1470.0)
    assert db_tonnage > bw_tonnage
    assert db_detail["by_mode"]["machine"] == pytest.approx(2070.0)
    # 缺体重时闭链 machine 动作仍保留外载吨位，不拒算
    db_nobw, _ = exercises.compute_volume_load(db_squat_sets, body_weight_kg=None)
    assert db_nobw == pytest.approx(600.0)

    # 2. 70 kg 3×60s 平板支撑 = 525.0 kg <= 3×10×20 kg 哑铃卧推 600.0 kg
    plank_sets = [{
        "category": "PLANK", "subCategory": "PLANK",
        "sets": 3, "reps": 0, "volume": 0, "duration": 180000.0,
    }]
    bench_sets = [{
        "category": "BENCH_PRESS", "subCategory": "DUMBBELL_BENCH_PRESS",
        "sets": 3, "reps": 30, "volume": 600000, "duration": 90000.0,
    }]
    plank_tonnage, plank_detail = exercises.compute_volume_load(plank_sets, body_weight_kg=70.0)
    bench_tonnage, _ = exercises.compute_volume_load(bench_sets, body_weight_kg=70.0)
    assert plank_tonnage == pytest.approx(525.0)
    assert bench_tonnage == pytest.approx(600.0)
    assert plank_tonnage <= bench_tonnage
    assert plank_detail["isometric_sec_per_rep"] == 6.0

    # 3. CARDIO/ 与 UNKNOWN/ 不计入吨位；ROW/INVERTED_ROW 走 bodyweight 分支
    non_str_sets = [
        {"category": "CARDIO", "subCategory": "", "sets": 2, "reps": 0, "duration": 120000.0},
        {"category": "UNKNOWN", "subCategory": "", "sets": 2, "reps": 20, "duration": 60000.0},
    ]
    ns_tonnage, ns_detail = exercises.compute_volume_load(non_str_sets, body_weight_kg=70.0)
    assert ns_tonnage == 0.0
    assert ns_detail["excluded_sets"] == 4
    assert ns_detail["counted_sets"] == 0

    inv_row_sets = [{
        "category": "ROW", "subCategory": "INVERTED_ROW",
        "sets": 3, "reps": 10, "volume": 0, "duration": 45000.0,
    }]
    inv_tonnage, inv_detail = exercises.compute_volume_load(inv_row_sets, body_weight_kg=70.0)
    assert inv_tonnage == pytest.approx(420.0)
    assert "bodyweight" in inv_detail["by_mode"]
    assert "isometric" not in inv_detail["by_mode"]
