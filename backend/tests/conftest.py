"""测试全局配置与共享工厂：隔离数据目录并提供内存库/配置/种子工厂。"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import Session, SQLModel, create_engine

_TMP = Path(tempfile.mkdtemp(prefix="hs-test-data-"))

os.environ["RAW_DATA_DIR"] = str(_TMP / "raw")
os.environ["DB_PATH"] = str(_TMP / "db" / "health.db")
os.environ["AUDIT_DIR"] = str(_TMP / "audit")
os.environ["GARMIN_TOKENSTORE"] = str(_TMP / "garmin_tokens")
os.environ["EXERCISE_CATALOG_DIR"] = str(_TMP / "exercise_catalog")

from app.config import Settings  # noqa: E402
from app.db.models import (  # noqa: E402
    DailyReportRow,
    RiskAssessmentRow,
    StandardDailyRow,
    TrainingSessionRow,
)


def mem_session() -> Session:
    """创建已建好全部表的内存 SQLite Session。"""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def make_settings(tmp_path: Path, **kw: Any) -> Settings:
    """创建隔离在 tmp_path 下的 Settings（忽略 .env）。"""
    kw.setdefault("qweather_private_key_path", tmp_path / "missing_qweather.pem")
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
        **kw,
    )


def seed_daily(session: Session, day: dt.date, **kw: Any) -> StandardDailyRow:
    row = StandardDailyRow(date=day, **kw)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def seed_report(
    session: Session, day: dt.date, payload: dict[str, Any] | None = None, *, version: int = 1
) -> DailyReportRow:
    row = DailyReportRow(date=day, payload=payload or {"date": day.isoformat()}, version=version)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def seed_session(
    session: Session,
    day: dt.date,
    *,
    sport: str = "running",
    title: str = "Easy Run",
    status: str = "confirmed",
    **kw: Any,
) -> TrainingSessionRow:
    row = TrainingSessionRow(date=day, sport=sport, title=title, status=status, **kw)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def seed_risk(
    session: Session,
    day: dt.date,
    *,
    priority: str = "P4",
    data_state: str = "A",
    rules: list[str] | None = None,
    rule_version: str = "1.3.0",
    **kw: Any,
) -> RiskAssessmentRow:
    row = RiskAssessmentRow(
        date=day,
        priority=priority,
        data_state=data_state,
        triggered_rules={"rules": list(rules or [])},
        rule_version=rule_version,
        **kw,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@pytest.fixture
def db_session() -> Iterator[Session]:
    with mem_session() as sess:
        yield sess


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)
