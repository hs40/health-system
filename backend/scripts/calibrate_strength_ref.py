"""一次性离线标定力量静态参考分母 ``REFERENCE_IWVL``（load v2.0.0）。

用法（在 ``backend/`` 下运行）：
    .venv/Scripts/python.exe scripts/calibrate_strength_ref.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlmodel import Session, create_engine, select

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db.models import StandardDailyRow  # noqa: E402
from app.domain.load.sports import strength as strength_mod  # noqa: E402
from app.domain.load.standardize import (  # noqa: E402
    FOSTER_SRPE_PER_SCORE,
    REFERENCE_IWVL,
    estimate_strength_srpe,
)


def calibrate(
    activities_dir: Path,
    weights_by_date: dict[str, float] | None = None,
) -> tuple[float, int]:
    """扫描 Garmin 力量活动原始 JSON，无截距最小二乘拟合 ``REFERENCE_IWVL``。"""
    weights = weights_by_date or {}
    iwvls: list[float] = []
    targets: list[float] = []

    for path in sorted(activities_dir.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        items = payload if isinstance(payload, list) else [payload]
        for act in items:
            if (act.get("activityType") or {}).get("typeKey") != "strength_training":
                continue
            day_str = str(act.get("startTimeLocal") or "")[:10]
            bw = weights.get(day_str, 70.0)
            res = strength_mod.compute(act, body_weight_kg=bw)
            if res.value <= 0 or res.inputs.get("not_computable"):
                continue
            avg_ri = float(res.inputs.get("avg_ri") or 0.70)
            sets_counted = int(res.inputs.get("counted_sets") or 0)
            dur_min = float(act.get("duration") or 0.0) / 60.0
            _, _, srpe_est = estimate_strength_srpe(avg_ri, sets_counted, dur_min)
            if srpe_est <= 0:
                continue
            iwvls.append(res.value)
            targets.append(srpe_est / FOSTER_SRPE_PER_SCORE)

    if not iwvls:
        raise RuntimeError("未找到任何有效力量活动样本，无法标定 REFERENCE_IWVL")

    num = sum(x * x for x in iwvls)
    den = sum(x * y for x, y in zip(iwvls, targets, strict=True))
    fitted = round((num / den) * 100.0, 1)
    return fitted, len(iwvls)


def main() -> int:
    parser = argparse.ArgumentParser(description="标定力量参考分母 REFERENCE_IWVL")
    parser.add_argument("--check", action="store_true", help="校验与 standardize.py 常量一致")
    args = parser.parse_args()

    settings = get_settings()
    activities_dir = Path(settings.raw_data_dir) / "garmin" / "activities"
    weights_by_date: dict[str, float] = {}
    if settings.db_path.exists():
        engine = create_engine(settings.sqlite_url)
        with Session(engine) as session:
            for row in session.exec(select(StandardDailyRow)).all():
                if row.weight_kg is not None:
                    weights_by_date[row.date.isoformat()] = float(row.weight_kg)

    fitted, count = calibrate(activities_dir, weights_by_date)
    print(f"样本数: {count} | 拟合 REFERENCE_IWVL: {fitted} | 代码常量: {REFERENCE_IWVL}")
    if args.check and abs(fitted - REFERENCE_IWVL) / REFERENCE_IWVL > 0.01:
        print("校验失败：拟合值与代码常量偏差超过 1%", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
