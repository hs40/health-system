"""重算命令行入口：复用 ``recompute_service``，登记最早受影响日触发重算。"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import TrainingLoadRow
from app.db.session import engine
from app.domain.dates import local_today
from app.services import recompute_service


def _latest_load_date(session: Session) -> dt.date | None:
    row = session.exec(
        select(TrainingLoadRow).order_by(TrainingLoadRow.date.desc())  # type: ignore[attr-defined]
    ).first()
    return row.date if row else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="重算负荷与 ACWR（复用 recompute_service）")
    ap.add_argument(
        "--from", dest="start", help="最早受影响日 YYYY-MM-DD（缺省自动取最后有数据的日期）"
    )
    ap.add_argument("--days", type=int, default=7, help="未指定 --from 时，回溯的天数（默认 7）")
    args = ap.parse_args(argv)

    today = local_today(get_settings())
    with Session(engine) as session:
        if args.start:
            start = dt.date.fromisoformat(args.start)
        else:
            latest = _latest_load_date(session)
            start = min(latest or today, today - dt.timedelta(days=args.days))
        out = recompute_service.request(session, min(start, today))

    print(
        f"[recompute] {out.get('from')} → {out.get('to')}  days={out.get('days')} "
        f"status={out.get('status', 'running')} report={out.get('daily_report_generated')}"
    )
    if out.get("merged"):
        print(f"[recompute] 已有重算在执行（task={out.get('task_id')}），已合并为待处理")
        return 0
    if out.get("errors"):
        for e in out["errors"][:5]:
            print(f"  [x] {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
