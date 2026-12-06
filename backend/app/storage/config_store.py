"""运行时系统配置仓库（SQLite ``system_config`` + ``Settings`` 回退）。

设计原则：
- 密钥（如 ``llm.api_key``）不回传明文给前端，仅暴露 ``has_api_key`` 与脱敏后缀；
- 未在数据库覆盖的字段一律回退 ``Settings``（.env / 环境变量），保持向后兼容。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlmodel import Session

from app.adapters.llm import LlmRuntimeConfig
from app.config import Settings
from app.db.models import SystemConfigRow
from app.domain.training_profile import DEFAULT_GOAL_PRIORITIES, TrainingProfile

KEY_LLM = "llm"
KEY_TREDICT = "tredict"
KEY_TRAINING_PROFILE = "training_profile"


def get_config(session: Session, key: str) -> dict[str, Any] | None:
    row = session.get(SystemConfigRow, key)
    if row is None or not isinstance(row.value, dict):
        return None
    return dict(row.value)


def set_config(session: Session, key: str, value: dict[str, Any]) -> dict[str, Any]:
    now = dt.datetime.now()
    row = session.get(SystemConfigRow, key)
    if row is None:
        row = SystemConfigRow(key=key, value=dict(value), updated_at=now)
    else:
        row.value = dict(value)
        row.updated_at = now
    session.add(row)
    session.commit()
    return dict(row.value)


def mask_secret(secret: str | None) -> str | None:
    if not secret:
        return None
    s = secret.strip()
    if not s:
        return None
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:3]}***{s[-4:]}"


def effective_llm_config(session: Session, settings: Settings) -> LlmRuntimeConfig:
    """合并数据库配置与 ``Settings``，得到生效的通用大模型配置。"""
    saved = get_config(session, KEY_LLM) or {}
    env_key = (
        settings.llm_api_key.get_secret_value().strip()
        if settings.llm_api_key is not None
        else None
    )
    saved_key = str(saved.get("api_key") or "").strip() or None
    return LlmRuntimeConfig(
        provider=str(saved.get("provider") or settings.llm_provider or "deepseek").strip(),
        base_url=str(saved.get("base_url") or settings.llm_base_url).strip(),
        api_key=saved_key or env_key,
        model_daily=str(saved.get("model_daily") or settings.llm_model_daily).strip(),
        model_reasoning=str(
            saved.get("model_reasoning") or settings.llm_model_reasoning
        ).strip(),
        timeout_sec=float(saved.get("timeout_sec") or getattr(settings, "llm_timeout_sec", 90.0)),
    )


def save_llm_config(
    session: Session,
    *,
    provider: str,
    base_url: str,
    model_daily: str,
    model_reasoning: str,
    api_key: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    prev = get_config(session, KEY_LLM) or {}
    next_key = prev.get("api_key")
    if clear_api_key:
        next_key = None
    elif api_key is not None and api_key.strip():
        next_key = api_key.strip()
    payload = {
        "provider": provider.strip() or "deepseek",
        "base_url": base_url.strip(),
        "model_daily": model_daily.strip(),
        "model_reasoning": model_reasoning.strip(),
        "api_key": next_key,
    }
    return set_config(session, KEY_LLM, payload)


def is_tredict_sync_enabled(session: Session | None, settings: Settings) -> bool:
    """Tredict 旁路同步开关（DB 配置优先于环境变量）。"""
    if session is not None:
        try:
            saved = get_config(session, KEY_TREDICT)
            if saved is not None and "enabled" in saved:
                return bool(saved["enabled"])
        except Exception:  # noqa: BLE001 — 未迁移前/mock session 安全回退
            pass
    return bool(getattr(settings, "tredict_sync_enabled", True))


def set_tredict_sync_enabled(session: Session, enabled: bool) -> bool:
    set_config(session, KEY_TREDICT, {"enabled": bool(enabled)})
    return bool(enabled)


def effective_training_profile(session: Session | None, settings: Settings) -> TrainingProfile:
    """读取用户运动画像与校准后心率靶区及哑铃档位参数。"""
    saved = (get_config(session, KEY_TRAINING_PROFILE) if session is not None else None) or {}
    max_hr = int(saved.get("hr_max_bpm") or getattr(settings, "hr_max_bpm", 180))
    rest_hr = int(saved.get("hr_rest_bpm") or getattr(settings, "hr_rest_bpm", 52))
    if max_hr <= rest_hr + 20:
        max_hr, rest_hr = 180, 52
    raw_weights = saved.get("dumbbell_weights_kg")
    if isinstance(raw_weights, list) and raw_weights:
        weights = tuple(sorted({round(float(w), 2) for w in raw_weights if float(w) > 0}))
    else:
        weights = tuple(settings.dumbbell_weights_kg)
    is_pair = (
        bool(saved["dumbbell_is_pair"])
        if "dumbbell_is_pair" in saved and saved["dumbbell_is_pair"] is not None
        else bool(settings.dumbbell_is_pair)
    )
    return TrainingProfile(
        max_hr=max_hr,
        rest_hr=rest_hr,
        age=int(saved.get("age") or 40),
        sex=str(saved.get("sex") or "male"),
        equipment_tier=str(saved.get("equipment_tier") or "tier1_home"),
        has_pullup_bar=(
            bool(saved["has_pullup_bar"])
            if "has_pullup_bar" in saved and saved["has_pullup_bar"] is not None
            else True
        ),
        pullup_stage=int(saved.get("pullup_stage") or 1),
        pullup_hang_sec=int(saved["pullup_hang_sec"])
        if "pullup_hang_sec" in saved and saved["pullup_hang_sec"] is not None
        else 25,
        lthr_bpm=int(saved["lthr_bpm"]) if saved.get("lthr_bpm") is not None else None,
        lt_pace_sec_per_km=(
            float(saved["lt_pace_sec_per_km"])
            if saved.get("lt_pace_sec_per_km") is not None
            else None
        ),
        vo2max_field=(
            float(saved["vo2max_field"]) if saved.get("vo2max_field") is not None else None
        ),
        dumbbell_weights_kg=weights or tuple(settings.dumbbell_weights_kg),
        dumbbell_is_pair=is_pair,
        weekly_days_min=int(saved.get("weekly_days_min") or 4),
        weekly_days_max=int(saved.get("weekly_days_max") or 5),
        session_min_minutes=int(saved.get("session_min_minutes") or 40),
        session_max_minutes=int(saved.get("session_max_minutes") or 60),
        goal_priorities=DEFAULT_GOAL_PRIORITIES,
    )


def save_hr_calibration(session: Session, *, hr_max_bpm: int, hr_rest_bpm: int) -> dict[str, int]:
    prev = get_config(session, KEY_TRAINING_PROFILE) or {}
    prev["hr_max_bpm"] = int(hr_max_bpm)
    prev["hr_rest_bpm"] = int(hr_rest_bpm)
    set_config(session, KEY_TRAINING_PROFILE, prev)
    return {"hr_max_bpm": int(hr_max_bpm), "hr_rest_bpm": int(hr_rest_bpm)}


def save_dumbbell_config(
    session: Session, *, weights_kg: list[float], is_pair: bool
) -> dict[str, Any]:
    prev = get_config(session, KEY_TRAINING_PROFILE) or {}
    clean = sorted({round(float(w), 2) for w in weights_kg})
    prev["dumbbell_weights_kg"] = clean
    prev["dumbbell_is_pair"] = bool(is_pair)
    set_config(session, KEY_TRAINING_PROFILE, prev)
    return {"dumbbell_weights_kg": clean, "dumbbell_is_pair": bool(is_pair)}


def save_profile_settings(session: Session, **fields: Any) -> dict[str, Any]:
    """合并保存用户体质/器材/乳酸阈值配置项到 ``system_config``。"""
    prev = get_config(session, KEY_TRAINING_PROFILE) or {}
    allowed = {
        "equipment_tier",
        "has_pullup_bar",
        "pullup_stage",
        "pullup_hang_sec",
        "age",
        "sex",
        "lthr_bpm",
        "lt_pace_sec_per_km",
        "vo2max_field",
    }
    for k, v in fields.items():
        if k in allowed and v is not None:
            prev[k] = v
    set_config(session, KEY_TRAINING_PROFILE, prev)
    return prev
