"""存储层通用 SQLModel 辅助函数（按主键/复合键查询、upsert、日期区间查询）。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlmodel import Session, SQLModel, select


def get_by_key[T: SQLModel](session: Session, model: type[T], **keys: Any) -> T | None:
    return session.exec(select(model).filter_by(**keys)).first()


def upsert_by_key[T: SQLModel](
    session: Session,
    model: type[T],
    keys: dict[str, Any],
    values: dict[str, Any],
    *,
    commit: bool = True,
) -> T:
    row = get_by_key(session, model, **keys)
    if row is None:
        row = model(**keys, **values)
    else:
        for k, v in values.items():
            setattr(row, k, v)
    session.add(row)
    if commit:
        session.commit()
    return row


def list_date_range[T: SQLModel](
    session: Session, model: type[T], start: dt.date, end: dt.date
) -> list[T]:
    col = model.date  # type: ignore[attr-defined]
    return list(session.exec(select(model).where(col >= start, col <= end).order_by(col)).all())


def save_row[T: SQLModel](session: Session, row: T, *, refresh: bool = True) -> T:
    session.add(row)
    session.commit()
    if refresh:
        session.refresh(row)
    return row
