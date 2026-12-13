"""一次性历史 Garmin 室外活动天气回填 CLI（支持 --probe 探查原始 JSON）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.adapters.garmin import GarminAdapter, is_outdoor_gps_activity
from app.config import get_settings
from app.storage.activity_source import load_activities


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Garmin 室外 GPS 活动官方天气回填与单位探查")
    ap.add_argument(
        "--probe", metavar="ACTIVITY_ID", help="拉取单条活动原始天气 JSON 并打印（不写盘）"
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="仅统计待回填活动数，不请求 API / 不写盘"
    )
    ap.add_argument(
        "--apply", action="store_true", help="实际拉取并归档至 activity_weather/{id}.json"
    )
    ap.add_argument("--limit", type=int, default=0, help="最多拉取条数（0 表示不限）")
    args = ap.parse_args(argv)

    settings = get_settings()
    adapter = GarminAdapter(settings)
    raw_root = Path(settings.raw_data_dir) / "garmin"

    if args.probe:
        payload = adapter.client().get_activity_weather(str(args.probe))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    refs = load_activities(raw_root)
    candidates = [
        ref for ref in sorted(refs.values(), key=lambda x: x.activity_id)
        if is_outdoor_gps_activity(ref.payload)
        and not (raw_root / "activity_weather" / f"{ref.activity_id}.json").exists()
    ]
    if args.limit > 0:
        candidates = candidates[: args.limit]

    if args.dry_run or not args.apply:
        print(
            f"[backfill_weather] 总活动={len(refs)} 待回填室外GPS={len(candidates)} "
            f"(dry_run={not args.apply})"
        )
        return 0

    ok = skipped = failed = 0
    client = adapter.client()
    for ref in candidates:
        try:
            if adapter.sync_activity_weather(ref.activity_id, client_obj=client):
                ok += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[warn] activity_id={ref.activity_id}: {exc}", file=sys.stderr)
    print(f"[backfill_weather] done ok={ok} skipped={skipped} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
