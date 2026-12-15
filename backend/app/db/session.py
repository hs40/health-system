"""数据库连接与会话管理（SQLite + WAL）。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

_settings = get_settings()

engine = create_engine(_settings.sqlite_url, echo=False, connect_args={"check_same_thread": False})


def get_engine() -> Engine:
    """返回全局 SQLite WAL 引擎。"""
    return engine


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
    """开启 WAL、外键约束、15s busy_timeout 与 synchronous=NORMAL。"""
    cursor = dbapi_connection.cursor()
    for stmt in (
        "PRAGMA journal_mode=WAL",
        "PRAGMA foreign_keys=ON",
        "PRAGMA busy_timeout=15000",
        "PRAGMA synchronous=NORMAL",
    ):
        cursor.execute(stmt)
    cursor.close()


def init_db() -> None:
    """建表（幂等，用于开发与容器首启）。"""
    _settings.ensure_dirs()
    from app.db import models  # noqa: F401

    SQLModel.metadata.create_all(engine)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = Session(engine)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
