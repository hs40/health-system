"""数据库启动期自动备份与 Alembic 平滑迁移工具。

用于 Docker 容器入口（``deploy/entrypoint.sh``）及本地升级检查：
1. 若存在旧库且当前 revision 落后于 head，先使用 SQLite 在线 backup API 创建快照；
2. 自动清理旧快照，保留最近 ``keep_backups`` 份；
3. 兼容曾通过 ``create_all`` 初始化、未写入 ``alembic_version`` 的存量库；
4. 幂等执行 ``alembic upgrade head``。
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.config import get_settings

logger = logging.getLogger("hs.db.migrate")

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _inspect_sqlite(db_path: Path) -> tuple[set[str], str | None]:
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        rev: str | None = None
        if "alembic_version" in tables:
            row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
            rev = str(row[0]) if row else None
        return tables, rev
    finally:
        conn.close()


def _table_columns(db_path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            str(r[1])
            for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
    finally:
        conn.close()


def _detect_unversioned_baseline(db_path: Path, tables: set[str], head_rev: str | None) -> str:
    """对缺少 alembic_version 的存量库按表字段反推真实基线 revision。"""
    if "training_load" in tables and "aerobic_trimp" in _table_columns(db_path, "training_load"):
        return head_rev or "head"
    return "d4e5f6a7b8c9"


def _backup_sqlite(db_path: Path, *, keep_backups: int = 3) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    backup_path = db_path.parent / f"{db_path.name}.pre-migrate-{stamp}.bak"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    pattern = f"{db_path.name}.pre-migrate-*.bak"
    existing = sorted(db_path.parent.glob(pattern), key=lambda p: p.name, reverse=True)
    for stale in existing[keep_backups:]:
        stale.unlink(missing_ok=True)
    return backup_path


def backup_and_upgrade(db_path: Path | None = None, *, keep_backups: int = 3) -> dict:
    """检查并在需要时备份后迁移至 Alembic head。"""
    target = Path(db_path) if db_path is not None else Path(get_settings().db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    cfg = _alembic_config(target)
    head_rev = ScriptDirectory.from_config(cfg).get_current_head()

    backup_file: Path | None = None
    stamped_from: str | None = None

    if target.exists() and target.stat().st_size > 0:
        tables, current_rev = _inspect_sqlite(target)
        if current_rev == head_rev:
            return {
                "migrated": False,
                "already_head": True,
                "head": head_rev,
                "backup": None,
            }

        backup_file = _backup_sqlite(target, keep_backups=keep_backups)
        logger.info("已备份数据库至 %s", backup_file)

        if current_rev is None and "standard_daily" in tables:
            # 历史库通过 SQLModel.metadata.create_all() 建表且未记录 alembic_version：
            # 按 PRAGMA table_info 判定真实基线版本，避免误 stamp head 跳过后续迁移
            detected_rev = _detect_unversioned_baseline(target, tables, head_rev)
            command.stamp(cfg, detected_rev)
            stamped_from = detected_rev
            if detected_rev == head_rev:
                return {
                    "migrated": False,
                    "stamped": "head",
                    "head": head_rev,
                    "backup": str(backup_file),
                }

    command.upgrade(cfg, "head")
    logger.info("数据库迁移至 head=%s 完成", head_rev)
    return {
        "migrated": True,
        "already_head": False,
        "head": head_rev,
        "stamped_from": stamped_from,
        "backup": str(backup_file) if backup_file else None,
    }


def main() -> int:
    from app.logging_conf import setup_logging

    setup_logging()
    res = backup_and_upgrade()
    logger.info("启动迁移检查结果: %s", res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
