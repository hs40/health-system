"""历史数据跨模态常数标定 CLI（Volume Load kg ↔ Aerobic HRSS）。

支持 ``--dry-run``（只读诊断表，不写库）与 ``--apply``（写入最新 ``athlete_profile``）。
严禁硬编码个人常数进源码。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.db.models import AthleteProfileRow, BaselineRow, StandardDailyRow, TrainingLoadRow
from app.db.session import engine
from app.domain import load as load_domain
from app.domain.load.sports import running as run_mod
from app.domain.training_profile import effective_lthr_bpm
from app.storage import raw_store
from app.storage.activity_source import load_fit_messages, load_laps
from app.storage.config_store import effective_training_profile
from sse.load.calibration import DailyCalibrationSample, VlCalibrationResult, calibrate_vl_to_hrss


def _has_alcohol_flag(raw_root: Path, day: dt.date) -> bool:
    ll = raw_store.read_raw_json(raw_root, "lifestyle_logging", day)
    if not isinstance(ll, dict):
        return False
    text = json.dumps(ll, ensure_ascii=False).lower()
    return "alcohol" in text or "饮酒" in text or "酒" in text


def _strength_session_hrss(
    raw_root: Path,
    day: dt.date,
    *,
    max_hr: int,
    rest_hr: int,
    lthr_bpm: int | None,
) -> float:
    acts = raw_store.read_raw_json(raw_root, "activities", day)
    if not isinstance(acts, list):
        return 0.0
    total = 0.0
    for act in acts:
        if not isinstance(act, dict) or act.get("activityId") is None:
            continue
        tkey = str((act.get("activityType") or {}).get("typeKey") or "")
        if tkey != "strength_training":
            continue
        aid = str(act["activityId"])
        recs = load_fit_messages(raw_root, aid, {"record"}).by_type.get("record", [])
        laps = load_laps(raw_root, aid)
        res = run_mod.compute_hrss_rtss(
            recs,
            max_hr=max_hr,
            rest_hr=rest_hr,
            lthr_bpm=lthr_bpm,
            sex="male",
            sport="strength_training",
            duration_sec=float(act.get("durationSeconds") or act.get("duration") or 0.0),
            avg_hr=act.get("averageHR"),
            laps=laps,
        )
        if res.get("hrss") is not None:
            total += float(res["hrss"])
    return round(total, 2)


def run_calibration(session: Session, settings: Settings) -> VlCalibrationResult:
    """读取全量本地历史标准化日表、负荷与 FIT 力量心率，拟合个人 VL↔HRSS 常数。"""
    dailies = session.exec(select(StandardDailyRow).order_by(StandardDailyRow.date)).all()
    loads = session.exec(select(TrainingLoadRow).order_by(TrainingLoadRow.date)).all()
    if not loads:
        raise ValueError("training_load 表为空，请先运行重算后再执行 VL 标定")

    by_day_std = {r.date: r for r in dailies}
    by_day_load = {r.date: r for r in loads}

    # 基线参考（优先 ln_rmssd / rhr）
    baselines = {
        r.metric: r
        for r in session.exec(
            select(BaselineRow).order_by(BaselineRow.version.desc())  # type: ignore[attr-defined]
        ).all()
    }
    ln_base = baselines.get("ln_rmssd")
    rhr_base = baselines.get("resting_heart_rate")

    prof = effective_training_profile(session, settings)
    lthr = effective_lthr_bpm(prof)
    raw_root = Path(settings.raw_data_dir) / "garmin"

    samples: list[DailyCalibrationSample] = []
    for d, ld in sorted(by_day_load.items()):
        aer = float(ld.aerobic_hrss if ld.aerobic_hrss is not None else (ld.hrss_load or 0.0))
        vl = float(ld.strength_volume_load_kg or 0.0)
        if aer <= 0.0 and vl <= 0.0:
            continue

        nxt = by_day_std.get(d + dt.timedelta(days=1))
        ln_dz = rhr_dz = bb_dz = None
        confounder = False
        if nxt is not None:
            if nxt.sleep_duration_sec is not None and nxt.sleep_duration_sec < 6 * 3600:
                confounder = True
            if _has_alcohol_flag(raw_root, d):
                confounder = True
            if (
                nxt.hrv_last_night_avg is not None
                and nxt.hrv_last_night_avg > 0
                and ln_base is not None
                and ln_base.std > 0
            ):
                import math

                ln_dz = (math.log(float(nxt.hrv_last_night_avg)) - ln_base.mean) / max(
                    ln_base.std, 0.05
                )
            if (
                nxt.resting_heart_rate is not None
                and rhr_base is not None
                and rhr_base.std > 0
            ):
                # 正向化：RHR 越低越好
                rhr_dz = -(float(nxt.resting_heart_rate) - rhr_base.mean) / max(rhr_base.std, 1.5)
            if nxt.body_battery_morning is not None:
                bb_dz = (float(nxt.body_battery_morning) - 65.0) / 15.0

        str_hrss = 0.0
        if vl > 0.0 and aer <= 0.0:
            str_hrss = _strength_session_hrss(
                raw_root, d, max_hr=prof.max_hr, rest_hr=prof.rest_hr, lthr_bpm=lthr
            )

        samples.append(
            DailyCalibrationSample(
                aerobic_hrss=aer,
                strength_vl_kg=vl,
                strength_hrss=str_hrss,
                next_day_ln_rmssd_delta_z=ln_dz,
                next_day_rhr_delta_z=rhr_dz,
                next_day_bb_delta_z=bb_dz,
                exclude_confounder=confounder,
            )
        )

    return calibrate_vl_to_hrss(samples)


def apply_calibration(session: Session, res: VlCalibrationResult) -> AthleteProfileRow:
    """将标定常数写入最新一条 ``athlete_profile``（若不存在则创建默认档案行）。"""
    row = session.exec(
        select(AthleteProfileRow).order_by(AthleteProfileRow.assessed_at.desc())  # type: ignore[attr-defined]
    ).first()
    if row is None:
        row = AthleteProfileRow(id=f"prof-{dt.date.today().isoformat()}")
        session.add(row)
    row.vl_to_hrss_k = res.vl_to_hrss_k
    row.vl_ref_kg = res.vl_ref_kg
    row.vl_calibrated_at = dt.datetime.now()
    row.vl_calibration_meta_json = json.dumps(
        {
            "method": res.method,
            "anchor": "aerobic_hrss",
            "load_model_version": load_domain.std_mod.LOAD_MODEL_VERSION,
            "anchor1_k_physio": res.anchor1_k_physio,
            "anchor2_k_median": res.anchor2_k_median,
            "anchor2_k_p75": res.anchor2_k_p75,
            "anchor3_k_hr_floor": res.anchor3_k_hr_floor,
            "n_aerobic_days": res.n_aerobic_days,
            "n_strength_days": res.n_strength_days,
            "n_anchor1_aerobic": res.n_anchor1_aerobic,
            "n_anchor1_strength": res.n_anchor1_strength,
            "notes": res.notes,
        },
        ensure_ascii=False,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Volume Load ↔ Aerobic HRSS 个人常数标定工具")
    ap.add_argument("--dry-run", action="store_true", help="只读输出 3 锚点诊断表（不写库）")
    ap.add_argument("--apply", action="store_true", help="将标定常数写入 athlete_profile")
    args = ap.parse_args(argv)

    settings = get_settings()
    with Session(engine) as session:
        try:
            res = run_calibration(session, settings)
        except ValueError as exc:
            print(f"[calibrate_vl] {exc}", file=sys.stderr)
            return 2

        payload = {
            "mode": "apply" if args.apply else "dry_run",
            "vl_to_hrss_k": res.vl_to_hrss_k,
            "vl_ref_kg": res.vl_ref_kg,
            "method": res.method,
            "anchor1_k_physio": res.anchor1_k_physio,
            "anchor2_k_median": res.anchor2_k_median,
            "anchor2_k_p75": res.anchor2_k_p75,
            "anchor3_k_hr_floor": res.anchor3_k_hr_floor,
            "n_aerobic_days": res.n_aerobic_days,
            "n_strength_days": res.n_strength_days,
            "n_anchor1_aerobic": res.n_anchor1_aerobic,
            "n_anchor1_strength": res.n_anchor1_strength,
            "notes": res.notes,
        }
        if args.apply:
            row = apply_calibration(session, res)
            payload["profile_id"] = row.id
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
