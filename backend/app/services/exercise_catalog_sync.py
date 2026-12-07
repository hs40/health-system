"""Garmin 官方运动数据库同步服务（替换/升级 garmin_exercises.json + 中文详页 + 示意图）。

数据源（优先 ``connect.garmin.cn``，失败自动回退 ``connect.garmin.com``）：
- ``web-data/exercises/Exercises.json``（力量/有氧/HIIT 主表）
- ``web-data/exercises/Yoga.json`` / ``Pilates.json`` / ``Mobility.json``
- ``web-data/exercises/exerciseToEquipments.json``（动作器械映射）
- ``web-translations/exercise_types/exercise_types_zh_CN.properties``（官方简体中文）
- ``web-translations/exercise_types/exercise_types.properties``（官方英文）
- ``web-data/exercises/zh-CN/<CAT>/<SUB>.json``（详页：难度/简介/分步要领/提示/示意图）
"""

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

logger = logging.getLogger("hs.services.exercise_catalog_sync")

GARMIN_ORIGINS: tuple[str, ...] = (
    "https://connect.garmin.cn",
    "https://connect.garmin.com",
)

GOOGLE_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1OaqIaBhPk4xBnkqVPYvFpj2HZNk_ISX0zHgWfA0WXkQ/export?format=csv"
)

SAFE_IMAGE_FILENAME_RE = re.compile(r"^[A-Z0-9_]+__[A-Z0-9_]+\.jpg$")

EQUIPMENT_ZH: dict[str, str] = {
    "ANKLE_WEIGHT": "脚踝负重沙袋",
    "BAND": "弹力带",
    "BARBELL": "杠铃",
    "BATTLE_ROPE": "战绳",
    "BENCH": "训练凳",
    "BIKE": "单车/骑行台",
    "BOSU_BALL": "波速球",
    "BOX": "跳箱",
    "CABLE_MACHINE": "龙门架/绳索机",
    "DUMBBELL": "哑铃",
    "EZ_BAR": "曲杆杠铃",
    "FOAM_ROLLER": "泡沫轴",
    "JUMP_ROPE": "跳绳",
    "KETTLEBELL": "壶铃",
    "MACHINE": "固定器械",
    "MAT": "训练垫",
    "MEDICINE_BALL": "药球",
    "OTHER": "其他器材",
    "PACK_WEIGHT": "负重背包",
    "PLATE": "杠铃片",
    "PULLUP_BAR": "引体向上杆",
    "RINGS": "吊环",
    "ROPE": "绳索",
    "ROWER": "划船机",
    "SANDBAG": "沙袋",
    "SLED": "雪橇",
    "SLIDING_DISC": "滑行盘",
    "SMITH_MACHINE": "史密斯机",
    "SQUAT_RACK": "深蹲架",
    "SWISS_BALL": "健身球",
    "TRX": "TRX 悬挂带",
    "WEIGHT_VEST": "负重背心",
}


def _fetch_bytes(path_or_url: str, *, timeout: float = 15.0) -> bytes:
    urls = (
        [path_or_url]
        if path_or_url.startswith("http://") or path_or_url.startswith("https://")
        else [f"{origin}{path_or_url}" for origin in GARMIN_ORIGINS]
    )
    last_exc: Exception | None = None
    for url in urls:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001 — 自动回退下一个源
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def _decode_properties_value(val: str) -> str:
    if "\\u" in val or "\\n" in val or "\\t" in val:
        try:
            return codecs.decode(val, "unicode_escape")
        except Exception:  # noqa: BLE001
            return val
    return val


def parse_properties(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("!") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = _decode_properties_value(v.strip())
    return out


def _resolve_translation(
    props: dict[str, str],
    cat: str,
    sub: str,
) -> str | None:
    for candidate in (f"{cat}_{sub}", f"exercise_type_{sub}"):
        val = props.get(candidate)
        if val:
            return val
    return None


def _pretty_en(name: str) -> str:
    return " ".join(w.capitalize() for w in name.lower().split("_") if w)


def _load_sheet_found_keys(*, timeout: float = 12.0) -> set[str]:
    """从 GarminExercisesCollector 公开 Google Sheet 补充带详页（FOUND=TRUE）的候选键。"""
    found: set[str] = set()
    try:
        raw = _fetch_bytes(GOOGLE_SHEET_CSV_URL, timeout=timeout).decode("utf-8-sig")
    except Exception as exc:  # noqa: BLE001 — Google Sheet 不可达时不阻断 Garmin 官方同步
        logger.info("跳过 Google Sheet 候选表拉取（不影响官方库同步）: %s", exc)
        return found

    rows = list(csv.reader(io.StringIO(raw)))
    for row in rows:
        if len(row) >= 4 and row[3].strip().upper() == "TRUE":
            cat = row[1].strip().upper()
            sub = row[2].strip().upper()
            if cat and sub:
                found.add(f"{cat}/{sub}")
    return found


def _atomic_write_json(path: Path, payload: Any, *, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )
    tmp.replace(path)


def _fetch_detail_and_image(
    key: str,
    images_dir: Path,
    *,
    fallback_images_dir: Path | None = None,
    force_images: bool = False,
) -> tuple[str, dict[str, Any] | None, bool]:
    """抓取单个动作的 zh-CN 详页与 heroImage。返回 ``(key, detail | None, downloaded)``。"""
    cat, _, sub = key.partition("/")
    if not cat or not sub:
        return key, None, False

    raw_bytes: bytes | None = None
    for origin in GARMIN_ORIGINS:
        url = f"{origin}/web-data/exercises/zh-CN/{cat}/{sub}.json"
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}),
                timeout=12.0,
            ) as resp:
                raw_bytes = resp.read()
                break
        except urllib.error.HTTPError as he:
            if he.code == 404:
                return key, None, False
        except Exception:  # noqa: BLE001
            continue

    if not raw_bytes:
        return key, None, False

    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return key, None, False

    if not isinstance(doc, dict):
        return key, None, False

    steps: list[str] = []
    for st in doc.get("exerciseSteps") or []:
        if isinstance(st, dict) and st.get("instructions"):
            steps.append(str(st["instructions"]).strip())

    tips = [str(t).strip() for t in (doc.get("tips") or []) if str(t).strip()]

    hero_rel = str(doc.get("heroImage") or "").strip()
    image_file: str | None = None
    image_remote_url: str | None = None
    downloaded_img = False

    if hero_rel:
        if hero_rel.startswith("http://") or hero_rel.startswith("https://"):
            image_remote_url = hero_rel
        else:
            suffix = hero_rel if hero_rel.startswith("/") else f"/{hero_rel}"
            image_remote_url = f"{GARMIN_ORIGINS[0]}{suffix}"
        candidate_name = f"{cat}__{sub}.jpg"
        if SAFE_IMAGE_FILENAME_RE.match(candidate_name):
            img_path = images_dir / candidate_name
            fb_path = (fallback_images_dir / candidate_name) if fallback_images_dir else None
            has_local = img_path.exists() and img_path.stat().st_size > 0
            has_fb = fb_path is not None and fb_path.exists() and fb_path.stat().st_size > 0
            if not force_images and (has_local or has_fb):
                image_file = candidate_name
            else:
                suffix = hero_rel if hero_rel.startswith("/") else f"/{hero_rel}"
                img_urls = (
                    [hero_rel]
                    if hero_rel.startswith("http")
                    else [f"{o}{suffix}" for o in GARMIN_ORIGINS]
                )
                for iu in img_urls:
                    try:
                        with urllib.request.urlopen(
                            urllib.request.Request(iu, headers={"User-Agent": "Mozilla/5.0"}),
                            timeout=12.0,
                        ) as r:
                            img_bytes = r.read()
                        if img_bytes:
                            images_dir.mkdir(parents=True, exist_ok=True)
                            tmp = img_path.with_suffix(".jpg.tmp")
                            tmp.write_bytes(img_bytes)
                            tmp.replace(img_path)
                            image_file = candidate_name
                            downloaded_img = True
                            break
                    except Exception:  # noqa: BLE001
                        continue

    detail = {
        "difficulty": str(doc.get("difficulty") or "").strip() or None,
        "description": str(doc.get("description") or "").strip() or None,
        "body_parts": str(doc.get("bodyParts") or "").strip() or None,
        "steps": steps,
        "tips": tips,
        "image_file": image_file,
        "image_remote_url": image_remote_url,
    }
    return key, detail, downloaded_img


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
    main_doc = json.loads(_fetch_bytes("/web-data/exercises/Exercises.json").decode("utf-8"))
    yoga_doc = json.loads(_fetch_bytes("/web-data/exercises/Yoga.json").decode("utf-8"))
    pilates_doc = json.loads(_fetch_bytes("/web-data/exercises/Pilates.json").decode("utf-8"))
    mobility_doc = json.loads(_fetch_bytes("/web-data/exercises/Mobility.json").decode("utf-8"))

    equip_raw = json.loads(
        _fetch_bytes("/web-data/exercises/exerciseToEquipments.json").decode("utf-8")
    )
    zh_props = parse_properties(
        _fetch_bytes("/web-translations/exercise_types/exercise_types_zh_CN.properties").decode("utf-8")
    )
    en_props = parse_properties(
        _fetch_bytes("/web-translations/exercise_types/exercise_types.properties").decode("utf-8")
    )

    # 1. 构造与 Garmin Exercises.json 兼容的 categories 树（主库优先，Yoga/Pilates/Mobility 补缺）
    merged_categories: dict[str, Any] = json.loads(json.dumps(main_doc.get("categories") or {}))
    workout_types_map: dict[str, set[str]] = {}

    def _register_workout(doc: dict[str, Any], wt: str, *, additive_only: bool) -> None:
        for cat, cobj in (doc.get("categories") or {}).items():
            if not isinstance(cobj, dict):
                continue
            target_cat = merged_categories.setdefault(cat, {"exercises": {}})
            target_ex = target_cat.setdefault("exercises", {})
            for sub, eobj in (cobj.get("exercises") or {}).items():
                key = f"{cat}/{sub}"
                workout_types_map.setdefault(key, set()).add(wt)
                if sub not in target_ex and isinstance(eobj, dict):
                    target_ex[sub] = {
                        "primaryMuscles": list(eobj.get("primaryMuscles") or []),
                        "secondaryMuscles": list(eobj.get("secondaryMuscles") or []),
                    }
                elif not additive_only and sub in target_ex and isinstance(eobj, dict):
                    workout_types_map.setdefault(key, set()).add(wt)

    _register_workout(main_doc, "strength", additive_only=False)
    _register_workout(yoga_doc, "yoga", additive_only=True)
    _register_workout(pilates_doc, "pilates", additive_only=True)
    _register_workout(mobility_doc, "mobility", additive_only=True)

    # 2. 解析官方器械映射
    equipments_map: dict[str, list[str]] = {}
    if isinstance(equip_raw, list):
        for cat_entry in equip_raw:
            if not isinstance(cat_entry, dict):
                continue
            cat = str(cat_entry.get("exerciseCategoryKey") or "").strip()
            for ex_entry in cat_entry.get("exercisesInCategory") or []:
                if not isinstance(ex_entry, dict):
                    continue
                sub = str(ex_entry.get("exerciseKey") or "").strip()
                if cat and sub:
                    eqs = [
                        str(e).strip()
                        for e in (ex_entry.get("equipmentKeys") or [])
                        if str(e).strip()
                    ]
                    equipments_map[f"{cat}/{sub}"] = eqs

    # 3. 收集已存在详页的动作 + Google Sheet FOUND + 项目已用动作键，作为详页探测候选
    existing_catalog: dict[str, Any] = {}
    for candidate_path in (catalog_out, existing_catalog_path):
        if candidate_path and candidate_path.exists():
            try:
                loaded = json.loads(candidate_path.read_text(encoding="utf-8"))
                existing_catalog = loaded.get("exercises") or {}
                if existing_catalog:
                    break
            except Exception:  # noqa: BLE001
                pass

    detail_candidates: set[str] = {
        k for k, v in existing_catalog.items() if isinstance(v, dict) and v.get("has_detail")
    }
    if use_google_sheet:
        detail_candidates |= _load_sheet_found_keys()
    if extra_keys:
        detail_candidates |= {k for k in extra_keys if "/" in k and not k.endswith("/")}

    all_keys: set[str] = set()
    for cat, cobj in merged_categories.items():
        for sub in (cobj.get("exercises") or {}):
            all_keys.add(f"{cat}/{sub}")
    # 仅探测存在于总库中的候选键
    probe_keys = sorted(detail_candidates & all_keys)

    details_fetched: dict[str, dict[str, Any]] = {}
    images_downloaded = 0
    detail_failures = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(
                _fetch_detail_and_image,
                k,
                images_dir,
                fallback_images_dir=fallback_images_dir,
                force_images=force_images,
            ): k
            for k in probe_keys
        }
        for fut in as_completed(futs):
            k = futs[fut]
            try:
                _k, det, dl = fut.result()
                if det is not None:
                    details_fetched[k] = det
                if dl:
                    images_downloaded += 1
            except Exception as exc:  # noqa: BLE001
                detail_failures += 1
                logger.warning("拉取动作详页失败 %s: %s", k, exc)

    # 4. 组装全量中文动作目录
    catalog_exercises: dict[str, dict[str, Any]] = {}
    category_zh: dict[str, str] = {}
    for cat in sorted(merged_categories):
        czh = zh_props.get(f"category_type_{cat}") or zh_props.get(f"{cat}_{cat}")
        if czh:
            category_zh[cat] = czh

    for cat in sorted(merged_categories):
        cobj = merged_categories[cat]
        for sub in sorted(cobj.get("exercises") or {}):
            eobj = cobj["exercises"][sub]
            key = f"{cat}/{sub}"
            p_muscles = [str(m) for m in (eobj.get("primaryMuscles") or []) if m]
            s_muscles = [str(m) for m in (eobj.get("secondaryMuscles") or []) if m]
            name_zh = _resolve_translation(zh_props, cat, sub)
            name_en = _resolve_translation(en_props, cat, sub) or _pretty_en(sub)
            eq_codes = equipments_map.get(key, [])
            eq_zh = [EQUIPMENT_ZH.get(c, c.lower().replace("_", " ")) for c in eq_codes]
            det = details_fetched.get(key)
            prev = existing_catalog.get(key) if isinstance(existing_catalog.get(key), dict) else {}

            has_detail = det is not None
            image_file = det.get("image_file") if det else None
            if not image_file and prev and prev.get("image_file"):
                prev_img = str(prev["image_file"])
                if SAFE_IMAGE_FILENAME_RE.match(prev_img) and (
                    (images_dir / prev_img).exists()
                    or (
                        fallback_images_dir is not None
                        and (fallback_images_dir / prev_img).exists()
                    )
                ):
                    image_file = prev_img

            catalog_exercises[key] = {
                "key": key,
                "category": cat,
                "sub_category": sub,
                "name_zh": name_zh,
                "name_en": name_en,
                "workout_types": sorted(workout_types_map.get(key, {"strength"})),
                "primary_muscles": p_muscles,
                "secondary_muscles": s_muscles,
                "equipments": eq_codes,
                "equipments_zh": eq_zh,
                "has_detail": has_detail,
                "difficulty": det.get("difficulty") if det else None,
                "description": det.get("description") if det else None,
                "body_parts": det.get("body_parts") if det else None,
                "steps": det.get("steps") if det else [],
                "tips": det.get("tips") if det else [],
                "image_file": image_file,
                "image_remote_url": det.get("image_remote_url") if det else None,
                "garmin_url": f"https://connect.garmin.com/modern/exercises/{cat}/{sub}",
            }

    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    stats = {
        "categories": len(merged_categories),
        "exercises_total": len(catalog_exercises),
        "zh_cn_named": sum(1 for v in catalog_exercises.values() if v["name_zh"]),
        "with_equipments": sum(1 for v in catalog_exercises.values() if v["equipments"]),
        "with_detail": sum(1 for v in catalog_exercises.values() if v["has_detail"]),
        "with_image": sum(1 for v in catalog_exercises.values() if v["image_file"]),
        "images_downloaded_now": images_downloaded,
        "detail_failures": detail_failures,
    }

    exercises_doc = {
        "_source": "garmin_official_Exercises_Yoga_Pilates_Mobility",
        "_updated_at": now_iso,
        "categories": merged_categories,
    }
    catalog_doc = {
        "_version": "2.0",
        "_updated_at": now_iso,
        "_source": "garmin_official_web_data_zh_CN",
        "stats": stats,
        "category_zh": category_zh,
        "exercises": catalog_exercises,
    }

    _atomic_write_json(exercises_out, exercises_doc, indent=2)
    _atomic_write_json(catalog_out, catalog_doc, indent=None)
    return {"ok": True, "updated_at": now_iso, **stats}
