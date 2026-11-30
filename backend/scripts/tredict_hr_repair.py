"""受控离线工具：修复 Tredict 云端丢失心率的历史活动（2026-11-30）。

背景
----
2026-11-26 ~ 11-29 期间 Tredict 健康数据接口返回 403，此时 ``POST /activity/upload``
仍返回 200 但在服务端静默剥离了全部心率数据；本地 ``fit/<aid>.fit`` 完好无损。
由于 Tredict 对重复文件返回 ``FILE_EXISTS`` 不会覆盖，本工具提供受控修复路径：

1. 默认 ``--dry-run``（只读）：先探针确认 ``check_health_access()`` 为 200，再列出
   「本地有有效 avg_hr、云端 summary.heartrate 缺失且本地 .fit 存在」的精确清单；
2. 人工确认清单后，使用 ``--apply --allow-ids <tredict_id,...>`` 仅对显式白名单
   逐条执行：保留原 notes → ``DELETE /activity/<tid>`` → 重传本地 ``.fit`` → 复验心率。

用法示例
--------
::

    # 1. 只读扫描
    python backend/scripts/tredict_hr_repair.py --dry-run

    # 2. 按显式白名单修复
    python backend/scripts/tredict_hr_repair.py --apply --allow-ids tid1,tid2
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

# 允许直接从仓库根或 backend/ 运行
_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.adapters.tredict import TredictAdapter  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402
from app.domain.matching import match_activities  # noqa: E402
from app.domain.strength.notes import NOTES_LIMIT_UPLOAD  # noqa: E402
from app.services.strength_notes_service import build_strength_activity_notes  # noqa: E402
from app.services.tredict_alerts import find_missing_hr_activities  # noqa: E402
from app.services.tredict_sync_service import (  # noqa: E402
    _refs_for_matching,
    fit_dir_for,
    garmin_raw_dir,
)
from app.storage.activity_source import load_activities  # noqa: E402


def scan_candidates(
    settings: Settings, tredict: TredictAdapter
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict]]:
    """只读扫描所有「本地有心率 + 本地有 FIT + 云端缺心率」的候选活动。"""
    activities = load_activities(garmin_raw_dir(settings))
    cloud_list = list(tredict.fetch_activity_list(extended=True))
    grefs, trefs = _refs_for_matching(activities, cloud_list)
    outcomes = match_activities(grefs, trefs)
    missing = find_missing_hr_activities(activities, cloud_list, outcomes)

    cloud_by_id = {
        str(item["id"]): item
        for item in cloud_list
        if isinstance(item, dict) and item.get("id") is not None
    }
    fit_root = fit_dir_for(settings)
    candidates: list[dict[str, Any]] = []
    for item in missing:
        aid = item["activity_id"]
        tid = item["tredict_id"]
        fit_path = fit_root / f"{aid}.fit"
        citem = cloud_by_id.get(tid) or {}
        candidates.append(
            {
                **item,
                "has_fit": fit_path.exists(),
                "fit_bytes": fit_path.stat().st_size if fit_path.exists() else 0,
                "cloud_notes": str(citem.get("notes") or ""),
                "cloud_title": str(citem.get("title") or ""),
            }
        )
    return candidates, activities, cloud_list


def apply_repair(
    settings: Settings,
    tredict: TredictAdapter,
    candidates: list[dict[str, Any]],
    activities: dict[str, Any],
    allow_ids: set[str],
) -> list[dict[str, Any]]:
    """仅对白名单内的 tredict_id 执行删除 + 重传（保留 notes）。"""
    fit_root = fit_dir_for(settings)
    results: list[dict[str, Any]] = []
    for item in candidates:
        tid = item["tredict_id"]
        aid = item["activity_id"]
        if tid not in allow_ids:
            continue
        fit_path = fit_root / f"{aid}.fit"
        if not fit_path.exists():
            results.append(
                {"tredict_id": tid, "activity_id": aid, "ok": False, "error": "missing_fit"}
            )
            continue

        ref = activities.get(aid)
        name = item["cloud_title"] or (str(ref.name) if ref is not None else "")
        notes = item["cloud_notes"] or build_strength_activity_notes(
            settings, ref, NOTES_LIMIT_UPLOAD
        )
        del_r = tredict.delete_activity(tid)
        if not del_r.get("ok"):
            results.append(
                {
                    "tredict_id": tid,
                    "activity_id": aid,
                    "ok": False,
                    "step": "delete",
                    "status": del_r.get("status"),
                    "error": del_r.get("text", ""),
                }
            )
            continue

        time.sleep(0.5)
        up_r = tredict.upload_activity(aid, fit_path.read_bytes(), name=name, notes=notes)
        results.append(
            {
                "tredict_id": tid,
                "activity_id": aid,
                "ok": bool(up_r.get("ok")),
                "step": "upload",
                "status": up_r.get("status"),
                "error": "" if up_r.get("ok") else up_r.get("text", ""),
            }
        )
        time.sleep(0.3)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="受控修复 Tredict 缺失心率活动")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="执行删除与重传（必须同时指定 --allow-ids 白名单）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读扫描候选清单（默认行为）",
    )
    parser.add_argument(
        "--allow-ids",
        default="",
        help="逗号分隔的 tredict_id 白名单（仅 --apply 时生效）",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    tredict = TredictAdapter(settings)

    ha = tredict.check_health_access()
    if not ha.get("ok"):
        print(
            f"[ABORT] Tredict 健康权限探针未通过：HTTP {ha.get('status')} "
            f"({ha.get('kind')}) {ha.get('detail')}",
            file=sys.stderr,
        )
        return 2

    candidates, activities, _ = scan_candidates(settings, tredict)
    print(f"扫描完成：共发现 {len(candidates)} 条云端缺心率活动")
    for c in candidates:
        print(
            f"  {c['date']} | tid={c['tredict_id']} | gid={c['activity_id']} "
            f"| avgHR={c['local_avg_hr']} | fit={c['fit_bytes']}B "
            f"| notes={len(c['cloud_notes'])}c | {c['name']}"
        )

    if not args.apply:
        if candidates:
            ids = ",".join(c["tredict_id"] for c in candidates if c["has_fit"])
            print(
                "\n[DRY-RUN] 未做任何修改。确认后可用以下白名单执行：\n"
                f"  --apply --allow-ids {ids}"
            )
        return 0

    allow_ids = {x.strip() for x in args.allow_ids.split(",") if x.strip()}
    if not allow_ids:
        print("[ABORT] --apply 必须配合 --allow-ids 显式白名单使用", file=sys.stderr)
        return 2

    res = apply_repair(settings, tredict, candidates, activities, allow_ids)
    ok_cnt = sum(1 for r in res if r.get("ok"))
    print(f"\n修复执行完成：成功 {ok_cnt}/{len(res)}")
    for r in res:
        print(f"  {r}")

    # 复验：重拉清单核对是否仍有缺心率
    time.sleep(1.0)
    after, _, _ = scan_candidates(settings, tredict)
    print(f"复验结果：云端仍缺心率活动数 = {len(after)}")
    return 0 if ok_cnt == len(res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
