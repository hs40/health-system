"""Volume Load ↔ Aerobic HRSS 个人常数标定引擎与 CLI 单测。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, SQLModel, create_engine, select

from app.db.models import AthleteProfileRow, BaselineRow, StandardDailyRow, TrainingLoadRow
from app.orchestrator.calibrate_vl_cli import apply_calibration, run_calibration
from sse.load.calibration import DailyCalibrationSample, calibrate_vl_to_hrss
from tests.conftest import make_settings


def test_calibrate_vl_three_anchors_pure_and_floor_guard() -> None:
    samples: list[DailyCalibrationSample] = []
    # 8 天纯有氧日：HRSS 30~90，次日客观恢复代价与负荷正相关
    for i in range(8):
        hrss = 30.0 + i * 8.0
        samples.append(
            DailyCalibrationSample(
                aerobic_hrss=hrss,
                strength_vl_kg=0.0,
                next_day_ln_rmssd_delta_z=-hrss * 0.012,
                next_day_rhr_delta_z=-hrss * 0.010,
            )
        )
    # 8 天纯力量日：VL 3000~10000 kg，次日恢复代价正相关，FIT 心率 HRSS 远低于真实神经肌负荷
    for i in range(8):
        vl = 3000.0 + i * 1000.0
        samples.append(
            DailyCalibrationSample(
                aerobic_hrss=0.0,
                strength_vl_kg=vl,
                strength_hrss=vl * 0.002,
                next_day_ln_rmssd_delta_z=-vl * 0.00010,
                next_day_rhr_delta_z=-vl * 0.00008,
            )
        )
    # 加入一条夜班/饮酒混杂异常日，锚点 1 应剔除
    samples.append(
        DailyCalibrationSample(
            aerobic_hrss=0.0,
            strength_vl_kg=1000.0,
            next_day_ln_rmssd_delta_z=-3.5,
            exclude_confounder=True,
        )
    )

    res = calibrate_vl_to_hrss(samples)
    assert res.method == "anchor1_physio_blended"
    assert res.n_anchor1_aerobic == 8
    assert res.n_anchor1_strength == 8
    assert res.anchor3_k_hr_floor is not None
    assert res.vl_to_hrss_k > res.anchor3_k_hr_floor
    assert res.vl_ref_kg > 1000.0


def test_calibrate_vl_cli_dry_run_and_apply(tmp_path) -> None:
    settings = make_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.db_path}")
    SQLModel.metadata.create_all(engine)

    d0 = dt.date(2026, 11, 1)
    with Session(engine) as session:
        session.add(
            BaselineRow(
                metric="ln_rmssd",
                version=3,
                window_days=28,
                mean=4.0,
                std=0.2,
                p10=3.7,
                p90=4.3,
                mature=True,
            )
        )
        session.add(
            BaselineRow(
                metric="resting_heart_rate",
                version=3,
                window_days=28,
                mean=52.0,
                std=2.5,
                p10=49.0,
                p90=55.0,
                mature=True,
            )
        )
        for i in range(14):
            day = d0 + dt.timedelta(days=i)
            is_str = i % 2 == 1
            session.add(
                StandardDailyRow(
                    date=day,
                    resting_heart_rate=53 if is_str else 51,
                    hrv_last_night_avg=48.0 if is_str else 56.0,
                    sleep_duration_sec=8 * 3600,
                    body_battery_morning=70 if is_str else 80,
                )
            )
            session.add(
                TrainingLoadRow(
                    date=day,
                    combined=0.0,
                    method="dual_track_hrss_vl_v3",
                    aerobic_hrss=0.0 if is_str else 55.0,
                    strength_volume_load_kg=6000.0 + i * 200.0 if is_str else 0.0,
                )
            )
        session.commit()

        res = run_calibration(session, settings)
        assert res.vl_to_hrss_k > 0
        # dry-run 前 athlete_profile 为空
        assert session.exec(select(AthleteProfileRow)).first() is None

        prof = apply_calibration(session, res)
        assert prof.vl_to_hrss_k == res.vl_to_hrss_k
        assert prof.vl_ref_kg == res.vl_ref_kg
        assert prof.vl_calibrated_at is not None
        assert prof.vl_calibration_meta_json is not None


def test_calibrate_vl_uses_latest_baseline_version_not_version_1(tmp_path, monkeypatch) -> None:
    """存在 version=1, 2, 10 多行基线时，run_calibration 必须严格取 version=10。"""
    import math

    import app.orchestrator.calibrate_vl_cli as cal_cli

    settings = make_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.db_path}")
    SQLModel.metadata.create_all(engine)

    d0 = dt.date(2026, 11, 1)
    with Session(engine) as session:
        # 故意写入 version=1 (旧值 mean=3.0), version=2, version=10 (最新值 mean=4.5)
        for ver, ln_mean, rhr_mean in ((1, 3.0, 62.0), (2, 3.5, 58.0), (10, 4.5, 50.0)):
            session.add(
                BaselineRow(
                    metric="ln_rmssd",
                    version=ver,
                    window_days=28,
                    mean=ln_mean,
                    std=0.2,
                    p10=ln_mean - 0.3,
                    p90=ln_mean + 0.3,
                    mature=True,
                )
            )
            session.add(
                BaselineRow(
                    metric="resting_heart_rate",
                    version=ver,
                    window_days=28,
                    mean=rhr_mean,
                    std=2.0,
                    p10=rhr_mean - 2.0,
                    p90=rhr_mean + 2.0,
                    mature=True,
                )
            )
        for i in range(12):
            day = d0 + dt.timedelta(days=i)
            is_str = i % 2 == 1
            session.add(
                StandardDailyRow(
                    date=day,
                    resting_heart_rate=52,
                    hrv_last_night_avg=90.0,
                    sleep_duration_sec=8 * 3600,
                    body_battery_morning=80,
                )
            )
            session.add(
                TrainingLoadRow(
                    date=day,
                    combined=0.0,
                    method="dual_track_hrss_vl_v3",
                    aerobic_hrss=0.0 if is_str else 50.0,
                    strength_volume_load_kg=6000.0 + i * 200.0 if is_str else 0.0,
                )
            )
        session.commit()

    orig_fn = calibrate_vl_to_hrss
    captured: list[DailyCalibrationSample] = []
    monkeypatch.setattr(
        cal_cli,
        "calibrate_vl_to_hrss",
        lambda s: (captured.extend(s), orig_fn(s))[1],
    )
    with Session(engine) as session:
        cal_cli.run_calibration(session, settings)
    assert captured
    expected_ln_dz = (math.log(90.0) - 4.5) / 0.2
    expected_rhr_dz = -(52.0 - 50.0) / 2.0
    assert abs((captured[0].next_day_ln_rmssd_delta_z or 0.0) - expected_ln_dz) < 1e-6
    assert abs((captured[0].next_day_rhr_delta_z or 0.0) - expected_rhr_dz) < 1e-6
