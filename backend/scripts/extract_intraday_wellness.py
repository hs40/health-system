"""离线提取 ``health_snapshot/*.zip`` 逐分钟压力与身体电量，并生成全量完整度报告。

用法：
    python scripts/extract_intraday_wellness.py
    python scripts/extract_intraday_wellness.py --since 2025-07-03 --until 2026-12-07 --force
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402
from app.services.intraday_wellness_service import (  # noqa: E402
    coverage_summary,
    extract_and_save_wellness_zip,
)


def _collapse_ranges(dates: list[str]) -> list[str]:
    if not dates:
        return []
    parsed = sorted(dt.date.fromisoformat(d) for d in dates)
    ranges: list[str] = []
    start = prev = parsed[0]
    for cur in parsed[1:]:
        if (cur - prev).days == 1:
            prev = cur
        else:
            r = (
                f"{start.isoformat()}..{prev.isoformat()}"
                if start != prev
                else start.isoformat()
            )
            ranges.append(r)
            start = prev = cur
    r_last = (
        f"{start.isoformat()}..{prev.isoformat()}"
        if start != prev
        else start.isoformat()
    )
    ranges.append(r_last)
    return ranges


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="提取逐分钟压力与身体电量并输出完整度报告")
    ap.add_argument("--since", help="起始日期 YYYY-MM-DD（默认取最早日期）")
    ap.add_argument("--until", help="结束日期 YYYY-MM-DD（默认取最新 daily_summary 日期）")
    ap.add_argument("--force", action="store_true", help="强制覆盖已有派生 JSON")
    args = ap.parse_args(argv)

    settings = get_settings()
    raw_root = Path(settings.raw_data_dir) / "garmin"
    derived_root = Path(settings.raw_data_dir).parent / "derived"
    derived_dir = derived_root / "intraday_wellness"
    hs_dir = raw_root / "health_snapshot"
    ds_dir = raw_root / "daily_summary"

    zip_files = sorted(hs_dir.glob("*.zip")) if hs_dir.exists() else []
    ds_files = sorted(ds_dir.glob("*.json")) if ds_dir.exists() else []
    if not zip_files and not ds_files:
        print("[abort] 未找到 health_snapshot 或 daily_summary 数据")
        return 1

    first_file = ds_files[0] if ds_files else zip_files[0]
    last_file = ds_files[-1] if ds_files else zip_files[-1]
    min_date = dt.date.fromisoformat(args.since or first_file.stem)
    max_date = dt.date.fromisoformat(args.until or last_file.stem)

    extracted = skipped = errors = 0
    bb_mismatches: list[dict] = []

    for zp in zip_files:
        try:
            day = dt.date.fromisoformat(zp.stem)
        except ValueError:
            continue
        if day < min_date or day > max_date:
            continue
        out_path = derived_dir / f"{day.isoformat()}.json"
        existed = out_path.exists()
        try:
            data = extract_and_save_wellness_zip(zp, derived_dir, day, force=args.force)
        except Exception as exc:  # noqa: BLE001
            errors += 1
            print(f"  [ERR] {zp.name}: {exc}")
            continue
        if existed and not args.force:
            skipped += 1
        else:
            extracted += 1

        # 对拍 daily_summary 身体电量高/低值（仅在 1 分钟完整日且偏差 >2 时记录）
        ds_path = ds_dir / f"{day.isoformat()}.json"
        if data and data.get("completeness") == "complete" and ds_path.exists():
            try:
                ds_obj = json.loads(ds_path.read_text(encoding="utf-8"))
                ds_hi = ds_obj.get("bodyBatteryHighestValue")
                ds_lo = ds_obj.get("bodyBatteryLowestValue")
                bb_hi = data.get("bb_max")
                bb_lo = data.get("bb_min")
                if ds_hi is not None and bb_hi is not None and abs(int(ds_hi) - int(bb_hi)) > 2:
                    bb_mismatches.append(
                        {
                            "date": day.isoformat(),
                            "ds_hi": ds_hi,
                            "fit_hi": bb_hi,
                            "ds_lo": ds_lo,
                            "fit_lo": bb_lo,
                        }
                    )
            except Exception:  # noqa: BLE001
                pass

    summary = coverage_summary(raw_root, derived_root, min_date, max_date)
    summary["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    summary["extraction"] = {"extracted": extracted, "skipped": skipped, "errors": errors}
    summary["one_min"]["missing_ranges"] = _collapse_ranges(summary["one_min"]["missing_dates"])
    summary["three_min"]["partial_ranges"] = _collapse_ranges(summary["three_min"]["partial_dates"])
    summary["bb_cross_check_mismatches"] = bb_mismatches[:20]
    summary["bb_cross_check_mismatch_count"] = len(bb_mismatches)

    derived_dir.mkdir(parents=True, exist_ok=True)
    report_path = derived_dir / "_completeness_report.json"
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[done] extracted={extracted} skipped={skipped} errors={errors}")
    print(f"[coverage] {summary['since']} ~ {summary['until']} ({summary['total_days']} days)")
    print(
        f"  1-min: complete={summary['one_min']['complete_days']} "
        f"partial={summary['one_min']['partial_days']} "
        f"missing={summary['one_min']['missing_days']} "
        f"ranges={summary['one_min']['missing_ranges']}"
    )
    print(
        f"  3-min: complete={summary['three_min']['complete_days']} "
        f"partial={summary['three_min']['partial_days']} "
        f"empty={summary['three_min']['empty_days']}"
    )
    print(f"  BB cross-check mismatches (>2): {len(bb_mismatches)}")
    print(f"[report] -> {report_path}")
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
