"""同步 Garmin 官方运动数据库（替换 garmin_exercises.json + 生成中文详页目录 + 下载示意图）。

用法：
    python scripts/sync_garmin_exercises.py --update-repo
    python scripts/sync_garmin_exercises.py --runtime
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402
from app.domain.strength import catalog, muscles  # noqa: E402
from app.services.exercise_catalog_sync import sync_exercise_catalog  # noqa: E402


def _collect_project_exercise_keys(raw_root: Path) -> set[str]:
    keys: set[str] = set()
    strength_dir = BACKEND / "app" / "domain" / "strength"
    ex_file = strength_dir / "exercises.json"
    if ex_file.exists():
        doc = json.loads(ex_file.read_text(encoding="utf-8"))
        keys.update((doc.get("exercises") or {}).keys())
    mv_file = strength_dir / "moves_zh.json"
    if mv_file.exists():
        doc = json.loads(mv_file.read_text(encoding="utf-8"))
        keys.update((doc.get("moves") or {}).keys())
    act_dir = raw_root / "garmin" / "activities"
    if act_dir.exists():
        for p in act_dir.glob("*.json"):
            try:
                items = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(items, list):
                continue
            for a in items:
                if not isinstance(a, dict):
                    continue
                for s in a.get("summarizedExerciseSets") or []:
                    cat = str(s.get("category") or "").strip()
                    sub = str(s.get("subCategory") or "").strip()
                    if cat and sub:
                        keys.add(f"{cat}/{sub}")
    return keys


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="同步 Garmin 官方动作数据库")
    ap.add_argument(
        "--update-repo",
        action="store_true",
        help="更新仓库内置 JSON 与 frontend/public/exercises 图像",
    )
    ap.add_argument("--runtime", action="store_true", help="更新运行时 data/exercise_catalog 目录")
    ap.add_argument("--force-images", action="store_true", help="强制重新下载所有动作示意图")
    ap.add_argument("--no-sheet", action="store_true", help="跳过 Google Sheet FOUND=TRUE 候选表")
    args = ap.parse_args(argv)

    if not args.update_repo and not args.runtime:
        args.update_repo = True

    settings = get_settings()
    extra = _collect_project_exercise_keys(Path(settings.raw_data_dir))
    print(f"[sync] collected project keys: {len(extra)}")

    if args.update_repo:
        strength_dir = BACKEND / "app" / "domain" / "strength"
        images_dir = ROOT / "frontend" / "public" / "exercises"
        res = sync_exercise_catalog(
            exercises_out=strength_dir / "garmin_exercises.json",
            catalog_out=strength_dir / "garmin_exercise_catalog.json",
            images_dir=images_dir,
            extra_keys=extra,
            existing_catalog_path=strength_dir / "garmin_exercise_catalog.json",
            use_google_sheet=not args.no_sheet,
            force_images=args.force_images,
        )
        print("[update-repo]", json.dumps(res, ensure_ascii=False))

    if args.runtime:
        rt_dir = Path(settings.exercise_catalog_dir)
        res = sync_exercise_catalog(
            exercises_out=rt_dir / "garmin_exercises.json",
            catalog_out=rt_dir / "garmin_exercise_catalog.json",
            images_dir=rt_dir / "images",
            fallback_images_dir=ROOT / "frontend" / "public" / "exercises",
            extra_keys=extra,
            existing_catalog_path=(
                BACKEND / "app" / "domain" / "strength" / "garmin_exercise_catalog.json"
            ),
            use_google_sheet=not args.no_sheet,
            force_images=args.force_images,
        )
        print("[runtime]", json.dumps(res, ensure_ascii=False))

    catalog.reload_cache()
    muscles.reload_cache()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
