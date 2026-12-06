"""Health System v4.0 一次性数据库迁移与历史回填脚本。

流程（严格按顺序执行，绝不调用 LLM 消耗 Token）：
1. 强制把 ``data/db/health.db`` 全量热备到 ``backups/health.db.bak-before-v4-<ts>``；
2. 执行 ``alembic upgrade head``；
3. 重算 ``exercise_e1rm_history``（复合动作 r_eff <= 10 门控）；
4. 逐日重算 ``training_load``（v3 HRSS + IWVL）与 ``acwr``（1.2.0）；
5. 确定性无 LLM 重建全部历史 ``daily_report``（v1.0.0 规则 + 5 实测目标 + 四档体重警示）；
6. 重建全部 ``weekly_report`` 与 ``monthly_report``。

用法（在 ``backend/`` 下运行）：
    .venv/Scripts/python.exe scripts/migrate_v4_backfill.py [--dry-run]
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import sqlite3
import subprocess
import sys
from pathlib import Path

from sqlmodel import Session, create_engine, select

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db.models import (  # noqa: E402
    DailyReportRow,
    MonthlyReportRow,
    StandardDailyRow,
    TrainingLoadRow,
    WeeklyReportRow,
)
from app.services import benchmark_service, report_service  # noqa: E402

logger = logging.getLogger("hs.scripts.migrate_v4_backfill")


def _backup_sqlite(src_db: Path, backup_dir: Path) -> Path:
    if not src_db.exists():
        raise FileNotFoundError(f"数据库文件不存在：{src_db}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = backup_dir / f"health.db.bak-before-v4-{ts}"
    src_conn = sqlite3.connect(str(src_db))
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    if not dst.exists() or dst.stat().st_size <= 0:
        raise RuntimeError(f"数据库备份校验失败：{dst}")
    return dst


def main() -> int:
    parser = argparse.ArgumentParser(description="Health System v4.0 迁移与历史回填")
    parser.add_argument("--dry-run", action="store_true", help="仅统计范围与数量，不写库不备份")
    parser.add_argument("--skip-backup", action="store_true", help="跳过自动备份（仅限测试库）")
    parser.add_argument("--skip-alembic", action="store_true", help="跳过 alembic upgrade head")
    parser.add_argument(
        "--backup-dir",
        default=None,
        help="覆盖备份目录（默认 /data/db/backups 或仓库根目录 backups/）",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    db_path = Path(settings.db_path)
    if not db_path.is_absolute():
        db_path = (BACKEND_DIR / db_path).resolve()
    raw_root = Path(settings.raw_data_dir)
    if not raw_root.is_absolute():
        raw_root = (BACKEND_DIR / raw_root).resolve()

    if args.dry_run:
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as s:
            std_n = len(s.exec(select(StandardDailyRow.date)).all())
            load_n = len(s.exec(select(TrainingLoadRow.date)).all())
            daily_n = len(s.exec(select(DailyReportRow.date)).all())
            weekly_n = len(s.exec(select(WeeklyReportRow.week_start)).all())
            monthly_n = len(s.exec(select(MonthlyReportRow.month)).all())
        print(
            {
                "dry_run": True,
                "db_path": str(db_path),
                "raw_root": str(raw_root),
                "standard_days": std_n,
                "load_days": load_n,
                "daily_reports": daily_n,
                "weekly_reports": weekly_n,
                "monthly_reports": monthly_n,
            }
        )
        return 0

    backup_path: Path | None = None
    if not args.skip_backup:
        if args.backup_dir:
            b_dir = Path(args.backup_dir)
        elif str(db_path).startswith("/data/db"):
            b_dir = db_path.parent / "backups"
        else:
            b_dir = REPO_ROOT / "backups"
        backup_path = _backup_sqlite(db_path, b_dir)
        logger.info("已备份生产库 -> %s (%d bytes)", backup_path, backup_path.stat().st_size)

    if not args.skip_alembic:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(BACKEND_DIR),
            check=True,
        )
        logger.info("Alembic 已升级到 head")

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )

    errors: list[str] = []
    with Session(engine) as session:
        # 1) 复合动作 e1RM 历史
        e1rm_res = benchmark_service.recompute_e1rm_history(session, raw_root)
        logger.info("e1RM 重算完成: %s", e1rm_res)

        # 2) 确定需重算的训练负荷与 ACWR 日期范围
        std_dates = sorted(session.exec(select(StandardDailyRow.date)).all())
        load_dates = sorted(session.exec(select(TrainingLoadRow.date)).all())
        daily_dates = sorted(session.exec(select(DailyReportRow.date)).all())
        weekly_starts = sorted(session.exec(select(WeeklyReportRow.week_start)).all())
        monthly_keys = sorted(session.exec(select(MonthlyReportRow.month)).all())

        all_dates = sorted(set(std_dates) | set(load_dates) | set(daily_dates))
        load_ok = 0
        acwr_ok = 0
        if all_dates:
            min_d, max_d = all_dates[0], all_dates[-1]
            cur_d = min_d
            while cur_d <= max_d:
                try:
                    report_service.recompute_day_load(session, cur_d, settings)
                    load_ok += 1
                    report_service.refresh_acwr(session, cur_d)
                    acwr_ok += 1
                except Exception as exc:  # noqa: BLE001
                    session.rollback()
                    errors.append(f"load/acwr {cur_d}: {exc}")
                cur_d += dt.timedelta(days=1)
        logger.info("负荷与 ACWR 重算完成: load=%d, acwr=%d", load_ok, acwr_ok)

        # 3) 无 LLM 重建既有日报
        daily_ok = 0
        for d in daily_dates:
            try:
                report_service.generate_daily(session, d, settings, during_recompute=True)
                daily_ok += 1
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"daily {d}: {exc}")
        logger.info("日报无 LLM 重建完成: %d / %d", daily_ok, len(daily_dates))

        # 4) 重建周报与月报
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
        logger.info(
            "周/月报重建完成: weekly=%d/%d, monthly=%d/%d",
            weekly_ok,
            len(weekly_starts),
            monthly_ok,
            len(monthly_keys),
        )

    summary = {
        "backup": str(backup_path) if backup_path else None,
        "e1rm": e1rm_res,
        "load_days": load_ok,
        "acwr_days": acwr_ok,
        "daily_reports": f"{daily_ok}/{len(daily_dates)}",
        "weekly_reports": f"{weekly_ok}/{len(weekly_starts)}",
        "monthly_reports": f"{monthly_ok}/{len(monthly_keys)}",
        "errors_count": len(errors),
        "errors_sample": errors[:5],
    }
    print(summary)
    return 0 if len(errors) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
