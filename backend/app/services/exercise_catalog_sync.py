"""Garmin 官方运动数据库同步服务（动作主表 + 器械映射 + 中英翻译 + 中文详页与示意图）。"""

from __future__ import annotations

import codecs
import csv
import datetime as dt
import io
import json
import logging
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from app.services._backfill_common import atomic_write_json

logger = logging.getLogger("hs.services.exercise_catalog_sync")
GARMIN_ORIGINS: tuple[str, ...] = ("https://connect.garmin.cn", "https://connect.garmin.com")
GOOGLE_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1OaqIaBhPk4xBnkqVPYvFpj2HZNk_ISX0zHgWfA0WXkQ/export?format=csv"
)
SAFE_IMAGE_FILENAME_RE = re.compile(r"^[A-Z0-9_]+__[A-Z0-9_]+\.jpg$")
_WORKOUT_FILES: tuple[tuple[str, str], ...] = (
    ("/web-data/exercises/Exercises.json", "strength"),
    ("/web-data/exercises/Yoga.json", "yoga"),
    ("/web-data/exercises/Pilates.json", "pilates"),
    ("/web-data/exercises/Mobility.json", "mobility"),
)
EQUIPMENT_ZH: dict[str, str] = {
    "ANKLE_WEIGHT": "脚踝负重沙袋", "BAND": "弹力带", "BARBELL": "杠铃",
    "BATTLE_ROPE": "战绳", "BENCH": "训练凳", "BIKE": "单车/骑行台",
    "BOSU_BALL": "波速球", "BOX": "跳箱", "CABLE_MACHINE": "龙门架/绳索机",
    "DUMBBELL": "哑铃", "EZ_BAR": "曲杆杠铃", "FOAM_ROLLER": "泡沫轴",
    "JUMP_ROPE": "跳绳", "KETTLEBELL": "壶铃", "MACHINE": "固定器械",
    "MAT": "训练垫", "MEDICINE_BALL": "药球", "OTHER": "其他器材",
    "PACK_WEIGHT": "负重背包", "PLATE": "杠铃片", "PULLUP_BAR": "引体向上杆",
    "RINGS": "吊环", "ROPE": "绳索", "ROWER": "划船机", "SANDBAG": "沙袋",
    "SLED": "雪橇", "SLIDING_DISC": "滑行盘", "SMITH_MACHINE": "史密斯机",
    "SQUAT_RACK": "深蹲架", "SWISS_BALL": "健身球", "TRX": "TRX 悬挂带",
    "WEIGHT_VEST": "负重背心",
}


def _candidate_urls(path_or_url: str) -> list[str]:
    if path_or_url.startswith(("http://", "https://")):
        return [path_or_url]
    suffix = path_or_url if path_or_url.startswith("/") else f"/{path_or_url}"
    return [f"{origin}{suffix}" for origin in GARMIN_ORIGINS]


def _fetch_optional_bytes(
    path_or_url: str, *, timeout: float = 12.0, stop_on_404: bool = False
) -> tuple[bytes | None, Exception | None]:
    last_exc: Exception | None = None
    for url in _candidate_urls(path_or_url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), None
        except urllib.error.HTTPError as he:
            if stop_on_404 and he.code == 404:
                return None, None
            last_exc = he
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    return None, last_exc


def _fetch_bytes(path_or_url: str, *, timeout: float = 15.0) -> bytes:
    data, last_exc = _fetch_optional_bytes(path_or_url, timeout=timeout)
    if data is not None:
        return data
    assert last_exc is not None
    raise last_exc


def _decode_properties_value(val: str) -> str:
    if any(tok in val for tok in ("\\u", "\\n", "\\t")):
        try:
            return codecs.decode(val, "unicode_escape")
        except Exception:  # noqa: BLE001
            return val
    return val


def parse_properties(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line and not line.startswith(("#", "!")) and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = _decode_properties_value(v.strip())
    return out


def _resolve_translation(props: dict[str, str], cat: str, sub: str) -> str | None:
    return props.get(f"{cat}_{sub}") or props.get(f"exercise_type_{sub}") or None


def _pretty_en(name: str) -> str:
    return " ".join(w.capitalize() for w in name.lower().split("_") if w)


def _has_image(
    images_dir: Path, fallback_dir: Path | None, name: str, *, require_nonempty: bool = True
) -> bool:
    for base in (images_dir, fallback_dir):
        if (
            base is not None
            and (p := base / name).exists()
            and (not require_nonempty or p.stat().st_size > 0)
        ):
            return True
    return False


def _load_sheet_found_keys(*, timeout: float = 12.0) -> set[str]:
    try:
        raw = _fetch_bytes(GOOGLE_SHEET_CSV_URL, timeout=timeout).decode("utf-8-sig")
    except Exception as exc:  # noqa: BLE001
        logger.info("跳过 Google Sheet 候选表拉取（不影响官方库同步）: %s", exc)
        return set()
    return {
        f"{cat}/{sub}"
        for row in csv.reader(io.StringIO(raw))
        if len(row) >= 4
        and row[3].strip().upper() == "TRUE"
        and (cat := row[1].strip().upper())
        and (sub := row[2].strip().upper())
    }


def _fetch_detail_and_image(
    key: str,
    images_dir: Path,
    *,
    fallback_images_dir: Path | None = None,
    force_images: bool = False,
) -> tuple[str, dict[str, Any] | None, bool]:
    """抓取单个动作的 zh-CN 详页与 heroImage。返回 (key, detail | None, downloaded)。"""
    cat, _, sub = key.partition("/")
    if not cat or not sub:
        return key, None, False
    raw_bytes, _ = _fetch_optional_bytes(
        f"/web-data/exercises/zh-CN/{cat}/{sub}.json", timeout=12.0, stop_on_404=True
    )
    if not raw_bytes:
        return key, None, False
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return key, None, False
    if not isinstance(doc, dict):
        return key, None, False

    steps = [
        str(st["instructions"]).strip()
        for st in (doc.get("exerciseSteps") or [])
        if isinstance(st, dict) and st.get("instructions")
    ]
    tips = [str(t).strip() for t in (doc.get("tips") or []) if str(t).strip()]
    hero_rel = str(doc.get("heroImage") or "").strip()
    image_file, image_remote_url, downloaded_img = None, None, False
    if hero_rel:
        image_remote_url = _candidate_urls(hero_rel)[0]
        candidate_name = f"{cat}__{sub}.jpg"
        if SAFE_IMAGE_FILENAME_RE.match(candidate_name):
            if not force_images and _has_image(images_dir, fallback_images_dir, candidate_name):
                image_file = candidate_name
            elif (img_bytes := _fetch_optional_bytes(hero_rel, timeout=12.0)[0]):
                images_dir.mkdir(parents=True, exist_ok=True)
                img_path = images_dir / candidate_name
                tmp = img_path.with_suffix(".jpg.tmp")
                tmp.write_bytes(img_bytes)
                tmp.replace(img_path)
                image_file, downloaded_img = candidate_name, True

    detail = {
        "difficulty": str(doc.get("difficulty") or "").strip() or None,
        "description": str(doc.get("description") or "").strip() or None,
        "body_parts": str(doc.get("bodyParts") or "").strip() or None,
        "steps": steps, "tips": tips,
        "image_file": image_file, "image_remote_url": image_remote_url,
    }
    return key, detail, downloaded_img


def _parse_equipments(equip_raw: Any) -> dict[str, list[str]]:
    if not isinstance(equip_raw, list):
        return {}
    out: dict[str, list[str]] = {}
    for cat_entry in equip_raw:
        if not isinstance(cat_entry, dict):
            continue
        cat = str(cat_entry.get("exerciseCategoryKey") or "").strip()
        for ex in cat_entry.get("exercisesInCategory") or []:
            if isinstance(ex, dict) and cat and (sub := str(ex.get("exerciseKey") or "").strip()):
                out[f"{cat}/{sub}"] = [
                    str(e).strip() for e in (ex.get("equipmentKeys") or []) if str(e).strip()
                ]
    return out


def _load_existing_catalog(*paths: Path | None) -> dict[str, Any]:
    for p in paths:
        if p and p.exists():
            try:
                if loaded := (json.loads(p.read_text(encoding="utf-8")).get("exercises") or {}):
                    return loaded
            except Exception:  # noqa: BLE001
                pass
    return {}


def sync_exercise_catalog(
    *,
    exercises_out: Path,
    catalog_out: Path,
    images_dir: Path,
    fallback_images_dir: Path | None = None,
    extra_keys: set[str] | None = None,
    existing_catalog_path: Path | None = None,
    use_google_sheet: bool = True,
    force_images: bool = False,
    max_workers: int = 8,
) -> dict[str, Any]:
    """从 Garmin 官方公开接口全量/增量同步动作库、肌肉映射、器械、中文详页与示意图。"""
    workout_docs = [(json.loads(_fetch_bytes(p).decode("utf-8")), wt) for p, wt in _WORKOUT_FILES]
    equipments_map = _parse_equipments(
        json.loads(_fetch_bytes("/web-data/exercises/exerciseToEquipments.json").decode("utf-8"))
    )
    zh_props = parse_properties(
        _fetch_bytes("/web-translations/exercise_types/exercise_types_zh_CN.properties").decode("utf-8")
    )
    en_props = parse_properties(
        _fetch_bytes("/web-translations/exercise_types/exercise_types.properties").decode("utf-8")
    )

    merged_cats: dict[str, Any] = json.loads(json.dumps(workout_docs[0][0].get("categories") or {}))
    workout_types_map: dict[str, set[str]] = {}
    for doc, wt in workout_docs:
        for cat, cobj in (doc.get("categories") or {}).items():
            if not isinstance(cobj, dict):
                continue
            target_ex = merged_cats.setdefault(cat, {"exercises": {}}).setdefault("exercises", {})
            for sub, eobj in (cobj.get("exercises") or {}).items():
                workout_types_map.setdefault(f"{cat}/{sub}", set()).add(wt)
                if sub not in target_ex and isinstance(eobj, dict):
                    target_ex[sub] = {
                        "primaryMuscles": list(eobj.get("primaryMuscles") or []),
                        "secondaryMuscles": list(eobj.get("secondaryMuscles") or []),
                    }

    existing_cat = _load_existing_catalog(catalog_out, existing_catalog_path)
    candidates = {k for k, v in existing_cat.items() if isinstance(v, dict) and v.get("has_detail")}
    if use_google_sheet:
        candidates |= _load_sheet_found_keys()
    if extra_keys:
        candidates |= {k for k in extra_keys if "/" in k and not k.endswith("/")}

    all_keys = {f"{c}/{s}" for c, co in merged_cats.items() for s in (co.get("exercises") or {})}
    details_fetched: dict[str, dict[str, Any]] = {}
    images_downloaded = detail_failures = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(
                _fetch_detail_and_image, k, images_dir,
                fallback_images_dir=fallback_images_dir, force_images=force_images,
            ): k
            for k in sorted(candidates & all_keys)
        }
        for fut in as_completed(futs):
            k = futs[fut]
            try:
                _k, det, dl = fut.result()
                if det is not None:
                    details_fetched[k] = det
                images_downloaded += int(dl)
            except Exception as exc:  # noqa: BLE001
                detail_failures += 1
                logger.warning("拉取动作详页失败 %s: %s", k, exc)

    category_zh = {
        cat: czh for cat in sorted(merged_cats)
        if (czh := zh_props.get(f"category_type_{cat}") or zh_props.get(f"{cat}_{cat}"))
    }
    catalog_exercises: dict[str, dict[str, Any]] = {}
    for cat in sorted(merged_cats):
        exercises = merged_cats[cat].get("exercises") or {}
        for sub in sorted(exercises):
            eobj, key = exercises[sub], f"{cat}/{sub}"
            eq_codes = equipments_map.get(key, [])
            det = details_fetched.get(key)
            prev = existing_cat.get(key) if isinstance(existing_cat.get(key), dict) else {}
            image_file = det.get("image_file") if det else None
            if not image_file and prev.get("image_file"):
                prev_img = str(prev["image_file"])
                if SAFE_IMAGE_FILENAME_RE.match(prev_img) and _has_image(
                    images_dir, fallback_images_dir, prev_img, require_nonempty=False
                ):
                    image_file = prev_img
            eq_zh = [EQUIPMENT_ZH.get(c, c.lower().replace("_", " ")) for c in eq_codes]
            catalog_exercises[key] = {
                "key": key, "category": cat, "sub_category": sub,
                "name_zh": _resolve_translation(zh_props, cat, sub),
                "name_en": _resolve_translation(en_props, cat, sub) or _pretty_en(sub),
                "workout_types": sorted(workout_types_map.get(key, {"strength"})),
                "primary_muscles": [str(m) for m in (eobj.get("primaryMuscles") or []) if m],
                "secondary_muscles": [str(m) for m in (eobj.get("secondaryMuscles") or []) if m],
                "equipments": eq_codes, "equipments_zh": eq_zh,
                "has_detail": det is not None,
                "difficulty": det.get("difficulty") if det else None,
                "description": det.get("description") if det else None,
                "body_parts": det.get("body_parts") if det else None,
                "steps": det.get("steps") if det else [], "tips": det.get("tips") if det else [],
                "image_file": image_file,
                "image_remote_url": det.get("image_remote_url") if det else None,
                "garmin_url": f"https://connect.garmin.com/modern/exercises/{cat}/{sub}",
            }

    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    vals = catalog_exercises.values()
    stats = {
        "categories": len(merged_cats), "exercises_total": len(catalog_exercises),
        "zh_cn_named": sum(1 for v in vals if v["name_zh"]),
        "with_equipments": sum(1 for v in vals if v["equipments"]),
        "with_detail": sum(1 for v in vals if v["has_detail"]),
        "with_image": sum(1 for v in vals if v["image_file"]),
        "images_downloaded_now": images_downloaded, "detail_failures": detail_failures,
    }
    atomic_write_json(
        exercises_out,
        {"_source": "garmin_official_Exercises_Yoga_Pilates_Mobility", "_updated_at": now_iso,
         "categories": merged_cats},
        indent=2,
    )
    atomic_write_json(
        catalog_out,
        {"_version": "2.0", "_updated_at": now_iso, "_source": "garmin_official_web_data_zh_CN",
         "stats": stats, "category_zh": category_zh, "exercises": catalog_exercises},
    )
    return {"ok": True, "updated_at": now_iso, **stats}
