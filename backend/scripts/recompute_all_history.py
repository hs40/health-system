"""全量历史负荷与单轨 42d/7d ACWR 重算流水线（Raw SSOT Recompute Pipeline）。

用法（在 ``backend/`` 下运行）：
    .venv/Scripts/python.exe scripts/recompute_all_history.py --full-rebuild --batch-size 200
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from sqlmodel import Session, delete, select

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings, get_settings  # noqa: E402
from app.db.models import (  # noqa: E402
    AcwrRow,
    DailyReportRow,
    MonthlyReportRow,
    StandardDailyRow,
    TrainingLoadRow,
    WeeklyReportRow,
)
from app.db.session import get_engine  # noqa: E402
from app.domain.algo_version import ACWR_VERSION  # noqa: E402
from app.schemas.domain import StandardDaily  # noqa: E402
from app.services import benchmark_service, report_service  # noqa: E402
from app.services.reports.daily_load import (  # noqa: E402
    build_dual_acwr_snapshot,
    compute_day_load,
)
from app.storage.derived_store import load_range  # noqa: E402
from app.storage.standard_store import get_standard  # noqa: E402


def _discover_activity_dates(raw_garmin_dir: Path) -> list[dt.date]:
    act_dir = raw_garmin_dir / "activities"
    if not act_dir.exists():
        return []
    dates: list[dt.date] = []
    for p in sorted(act_dir.glob("*.json")):
        try:
            dates.append(dt.date.fromisoformat(p.stem))
        except ValueError:
            continue
    return dates


def recompute_all_history(
    session: Session,
    settings: Settings,
    *,
    full_rebuild: bool = True,
    include_reports: bool = False,
    batch_size: int = 200,
) -> dict[str, object]:
    """从 Raw SSOT 全量重算 ``TrainingLoadRow`` 与单轨 42d/7d ``AcwrRow``，可选重建日/周/月报。"""
    raw_root = Path(settings.raw_data_dir)
    raw_garmin = raw_root / "garmin"
    act_dates = _discover_activity_dates(raw_garmin)

    e1rm_res: dict[str, int] | None = None
    daily_dates: list[dt.date] = []
    weekly_starts: list[dt.date] = []
    monthly_keys: list[str] = []
    std_dates: list[dt.date] = []
    if include_reports:
        e1rm_res = benchmark_service.recompute_e1rm_history(session, raw_root)
        std_dates = sorted(session.exec(select(StandardDailyRow.date)).all())
        daily_dates = sorted(session.exec(select(DailyReportRow.date)).all())
        weekly_starts = sorted(session.exec(select(WeeklyReportRow.week_start)).all())
        monthly_keys = sorted(session.exec(select(MonthlyReportRow.month)).all())

    if full_rebuild:
        session.exec(delete(AcwrRow))
        session.exec(delete(TrainingLoadRow))
        session.flush()

    load_count = 0
    for idx, day in enumerate(act_dates, start=1):
        sd = get_standard(session, day) or StandardDaily(date=day)
        if compute_day_load(session, day, sd, settings) is not None:
            load_count += 1
        if idx % batch_size == 0:
            session.flush()
    session.flush()

    all_loads = load_range(session, dt.date.min, dt.date.max)
    if not all_loads:
        session.commit()
        out: dict[str, object] = {
            "load_rows": 0,
            "acwr_rows": 0,
            "start": "",
            "end": "",
        }
        if include_reports:
            out.update(
                {
                    "e1rm": e1rm_res,
                    "daily_reports": "0/0",
                    "weekly_reports": "0/0",
                    "monthly_reports": "0/0",
                    "errors": [],
                }
            )
        return out

    aer_map = {
        row.date: float(
            row.aerobic_hrss if row.aerobic_hrss is not None else (row.hrss_load or 0.0)
        )
        for row in all_loads
    }
    str_map = {row.date: float(row.strength_volume_load_kg or 0.0) for row in all_loads}
    comb_map = {
        row.date: float(
            row.combined_calibrated_load
            if row.combined_calibrated_load is not None
            else row.combined
        )
        for row in all_loads
    }
    load_dates = [row.date for row in all_loads]
    start_d = min(load_dates)
    end_candidates = [max(load_dates)]
    if include_reports:
        if std_dates:
            end_candidates.append(max(std_dates))
        if daily_dates:
            end_candidates.append(max(daily_dates))
    end_d = max(end_candidates)

    acwr_count = 0
    total_days = (end_d - start_d).days + 1
    for idx in range(total_days):
        day = start_d + dt.timedelta(days=idx)
        snap = build_dual_acwr_snapshot(aer_map, str_map, comb_map, day)
        existing = session.exec(select(AcwrRow).where(AcwrRow.date == day)).first()
        data = {
            "ctl_42d": snap.ctl_42d,
            "atl_7d": snap.atl_7d,
            "tsb_42d": snap.tsb_42d,
            "acwr_42d": snap.acwr_42d,
            "monotony_7d": snap.monotony_7d,
            "weekly_strain": snap.weekly_strain,
            "acwr_uncertain": snap.acwr_uncertain,
            "acwr_version": ACWR_VERSION,
            "aerobic_acwr_28d": snap.aerobic_acwr_28d,
            "aerobic_acwr_zone": snap.aerobic_acwr_zone,
            "aerobic_monotony_7d": snap.aerobic_monotony_7d,
            "aerobic_cv_pct": snap.aerobic_cv_pct,
            "strength_acwr_28d": snap.strength_acwr_28d,
            "strength_acwr_zone": snap.strength_acwr_zone,
            "strength_volume_7d_kg": snap.strength_volume_7d_kg,
            "strength_volume_28d_ewma": snap.strength_volume_28d_ewma,
            "combined_acwr_28d": snap.combined_acwr_28d,
        }
        if existing is None:
            session.add(AcwrRow(date=day, **data))
        else:
            for k, v in data.items():
                setattr(existing, k, v)
            session.add(existing)
        acwr_count += 1
        if (idx + 1) % batch_size == 0:
            session.flush()
    session.commit()

    result: dict[str, object] = {
        "load_rows": load_count,
        "acwr_rows": acwr_count,
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
    }

    if include_reports:
        errors: list[str] = []
        daily_ok = 0
        for d in daily_dates:
            try:
                report_service.generate_daily(
                    session,
                    d,
                    settings,
                    during_recompute=True,
                    reuse_persisted_load=True,
                )
                daily_ok += 1
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"daily {d}: {exc}")

        weekly_ok = 0
        for ws in weekly_starts:
            try:
                report_service.generate_weekly(session, ws, settings)
                weekly_ok += 1
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"weekly {ws}: {exc}")

        monthly_ok = 0
        for ym in monthly_keys:
            try:
                report_service.generate_monthly(session, ym, settings)
                monthly_ok += 1
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"monthly {ym}: {exc}")

        result.update(
            {
                "e1rm": e1rm_res,
                "daily_reports": f"{daily_ok}/{len(daily_dates)}",
                "weekly_reports": f"{weekly_ok}/{len(weekly_starts)}",
                "monthly_reports": f"{monthly_ok}/{len(monthly_keys)}",
                "errors_count": len(errors),
                "errors": errors[:10],
            }
        )

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="全量重算训练负荷与单轨 42d/7d ACWR")
    parser.add_argument("--full-rebuild", action="store_true", help="清空并全量重建")
    parser.add_argument(
        "--include-reports", action="store_true", help="同步无 LLM 重建历史日/周/月报"
    )
    parser.add_argument("--batch-size", type=int, default=200, help="批量提交大小")
    args = parser.parse_args()

    settings = get_settings()
    engine = get_engine()
    with Session(engine) as session:
        try:
            summary = recompute_all_history(
                session,
                settings,
                full_rebuild=args.full_rebuild,
                include_reports=args.include_reports,
                batch_size=args.batch_size,
            )
        except Exception:
            session.rollback()
            raise
    print(f"重算完成: {summary}")
    return 0 if not summary.get("errors_count") else 1


if __name__ == "__main__":
    raise SystemExit(main())
