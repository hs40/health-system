"""负荷模型 v2.0.0、单轨 42d/7d ACWR、Foster 单一性与全量重算验收测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine, select

from app.config import Settings
from app.db.models import AcwrRow, TrainingLoadRow
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
from app.domain.load import acwr as acwr_mod
from app.domain.load import hr as hr_mod
from app.domain.load import standardize as std_mod
from app.domain.load.sports import running as running_mod
from app.domain.load.types import RawLoad
from app.domain.risk import RiskInput
from app.domain.risk import evaluate as evaluate_risk
from app.domain.strength import exercises
from app.domain.training_profile import TrainingProfile

BACKEND_APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_legacy_tredict_and_28d_constants_removed() -> None:
    """1. 旧体系清零回归：无 tredict 适配器/模型、无 CHRONIC_DAYS=28、无 60_000/130 常数。"""
    assert not (BACKEND_APP_DIR / "adapters" / "tredict.py").exists()
    assert not (BACKEND_APP_DIR / "storage" / "tredict_store.py").exists()
    models_text = (BACKEND_APP_DIR / "db" / "models.py").read_text(encoding="utf-8")
    assert "TredictActivityRow" not in models_text
    assert "TredictGeneratedRow" not in models_text
    assert "ctl_28d" not in models_text

    acwr_text = (BACKEND_APP_DIR / "domain" / "load" / "acwr.py").read_text(encoding="utf-8")
    assert "CHRONIC_DAYS = 28" not in acwr_text
    assert acwr_mod.CHRONIC_CTL_DAYS == 42

    std_text = (BACKEND_APP_DIR / "domain" / "load" / "standardize.py").read_text(encoding="utf-8")
    assert "60_000.0" not in std_text
    assert "130.0" not in std_text


def test_aerobic_hrss_physical_anchor_and_cold_start() -> None:
    """2. 有氧物理锚点：60min @ LTHR = 100.0（含实测 LTHR 与冷启动 LTHR0）。"""
    records = [{"t": s, "hr": 162} for s in range(3601)]
    trimp_res = running_mod.compute_second_trimp(records, max_hr=180, rest_hr=52, sex="male")
    assert trimp_res is not None
    score = running_mod.hrss_from_trimp(
        trimp_res[0], max_hr=180, rest_hr=52, lthr_bpm=162, sex="male"
    )
    assert abs(score - 100.0) <= 0.1

    lthr0 = hr_mod.cold_start_lthr(180, 52)
    records_cold = [{"t": s, "hr": lthr0} for s in range(3601)]
    trimp_cold = running_mod.compute_second_trimp(records_cold, max_hr=180, rest_hr=52, sex="male")
    assert trimp_cold is not None
    score_cold = running_mod.hrss_from_trimp(
        trimp_cold[0], max_hr=180, rest_hr=52, lthr_bpm=None, sex="male"
    )
    assert abs(score_cold - 100.0) <= 0.1


def test_strength_iwvl_and_foster_srpe_anchoring() -> None:
    """3. 同等 Tonnage 下高 %1RM (RIR 0) 显著高于低 %1RM (RIR 5)。"""
    # 2,500 kg·reps: 5 sets x 5 reps @ 100kg vs 5 sets x 10 reps @ 50kg (e1RM=118kg)
    e1rm_map = {"ROW/DUMBBELL_ROW": 118.0}
    iwvl_heavy, _ = exercises.compute_iwvl(
        [
            {
                "category": "ROW",
                "subCategory": "DUMBBELL_ROW",
                "sets": 5,
                "reps": 25,
                "volume": 2_500_000,
                "maxWeight": 100_000,
                "rir": 0,
            }
        ],
        70.0,
        e1rm_map=e1rm_map,
    )
    iwvl_light, _ = exercises.compute_iwvl(
        [
            {
                "category": "ROW",
                "subCategory": "DUMBBELL_ROW",
                "sets": 5,
                "reps": 50,
                "volume": 2_500_000,
                "maxWeight": 50_000,
                "rir": 5,
            }
        ],
        70.0,
        e1rm_map=e1rm_map,
    )
    s_heavy = std_mod.standardize(RawLoad("h", "strength_training", iwvl_heavy, "iwvl", "f")).score
    s_light = std_mod.standardize(RawLoad("l", "strength_training", iwvl_light, "iwvl", "f")).score
    assert s_heavy > 2.0 * s_light

    rpe_est, t_equiv, srpe_est = std_mod.estimate_strength_srpe(0.75, 24, 50.0)
    assert 6.5 <= rpe_est <= 7.5
    assert t_equiv == 40.0  # min(50 * 0.80, 24 * 2.5) = 40.0
    assert abs(srpe_est - t_equiv * rpe_est) <= 0.1


def test_single_track_42d_ewma_and_ctl_floor_protection() -> None:
    """4. 单轨 42d EWMA（α=2/43）、CTL_FLOOR=10.0 防护与 <14 活跃日 uncertain 标记。"""
    assert abs(acwr_mod.alpha(42) - (2.0 / 43.0)) < 1e-9
    start = dt.date(2026, 1, 1)
    loads = {start: 20.0, start + dt.timedelta(days=1): 40.0}
    series = acwr_mod.acwr_series(loads, start, start + dt.timedelta(days=1))
    d1 = series[start + dt.timedelta(days=1)]
    expected_ctl = (2.0 / 43.0) * 40.0 + (41.0 / 43.0) * 20.0
    expected_atl = 0.25 * 40.0 + 0.75 * 20.0
    assert abs(d1.chronic_ewma - expected_ctl) < 1e-6
    assert abs(d1.acute_ewma - expected_atl) < 1e-6
    # CTL < CTL_FLOOR(10.0) 时用 10.0 做分母防 ACWR 爆炸
    low_series = acwr_mod.acwr_series({start: 4.0}, start, start)
    assert low_series[start].ratio == 4.0 / acwr_mod.CTL_FLOOR
    assert low_series[start].acwr_uncertain is True


def test_foster_monotony_alert_and_coach_downgrade() -> None:
    """5. 波浪周 Monotony <= 1.55 正常；连续等荷无休周 Monotony >= 2.0 触发 P2 与 DOWNGRADE。"""
    wavy_mono, _ = acwr_mod.foster_monotony_strain([60, 45, 0, 70, 0, 45, 55])
    assert wavy_mono <= 1.55

    flat_mono, flat_strain = acwr_mod.foster_monotony_strain([40.0] * 7)
    assert flat_mono >= 2.0
    assert flat_strain >= 560.0

    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=dt.date(2026, 10, 26),
            acwr=1.1,
            atl=35.0,
            ctl=32.0,
            tsb=-3.0,
            monotony_7d=flat_mono,
        ),
        TrainingProfile(),
    )
    assert verdict.decision is CoachDecision.DOWNGRADE
    assert any("Monotony" in r for r in verdict.reasons)

    risk = evaluate_risk(
        RiskInput(
            on_date=dt.date(2026, 10, 26),
            acwr_ratio=1.1,
            tsb=-3.0,
            monotony_7d=flat_mono,
            sleep_score=80,
            body_battery_morning=75,
        )
    )
    assert "P2-MONOTONY" in risk.triggered_rules
    assert risk.evidence["monotony_7d"] == flat_mono


def test_recompute_all_history_idempotent(tmp_path: Path) -> None:
    """6. 全量重算幂等性：连续两次 --full-rebuild 产出完全一致的库表行与数值。"""
    import scripts.recompute_all_history as recompute_mod

    raw_act_dir = tmp_path / "raw" / "garmin" / "activities"
    raw_act_dir.mkdir(parents=True)
    sample_act = [
        {
            "activityId": 1001,
            "startTimeLocal": "2026-10-01 07:00:00",
            "activityType": {"typeKey": "running"},
            "duration": 2400.0,
            "averageHR": 140.0,
        }
    ]
    (raw_act_dir / "2026-10-01.json").write_text(json.dumps(sample_act), encoding="utf-8")
    (raw_act_dir / "2026-10-03.json").write_text(
        json.dumps(
            [
                {
                    "activityId": 1002,
                    "startTimeLocal": "2026-10-03 07:00:00",
                    "activityType": {"typeKey": "running"},
                    "duration": 1800.0,
                    "averageHR": 135.0,
                }
            ]
        ),
        encoding="utf-8",
    )

    db_path = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db_path}")
    SQLModel.metadata.create_all(engine)
    settings = Settings(
        db_path=db_path, raw_data_dir=tmp_path / "raw", audit_dir=tmp_path / "audit"
    )

    with Session(engine) as session:
        s1 = recompute_mod.recompute_all_history(session, settings, full_rebuild=True)
        loads_1 = [(r.date, r.combined) for r in session.exec(select(TrainingLoadRow)).all()]
        acwr_1 = [
            (r.date, r.ctl_42d, r.atl_7d, r.tsb_42d, r.acwr_42d, r.monotony_7d, r.weekly_strain)
            for r in session.exec(select(AcwrRow).order_by(AcwrRow.date)).all()  # type: ignore[arg-type]
        ]

        s2 = recompute_mod.recompute_all_history(session, settings, full_rebuild=True)
        loads_2 = [(r.date, r.combined) for r in session.exec(select(TrainingLoadRow)).all()]
        acwr_2 = [
            (r.date, r.ctl_42d, r.atl_7d, r.tsb_42d, r.acwr_42d, r.monotony_7d, r.weekly_strain)
            for r in session.exec(select(AcwrRow).order_by(AcwrRow.date)).all()  # type: ignore[arg-type]
        ]

    assert s1 == s2
    assert loads_1 == loads_2
    assert acwr_1 == acwr_2
    assert len(acwr_1) == 3  # 10-01, 10-02 (0 load), 10-03
