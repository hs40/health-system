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
