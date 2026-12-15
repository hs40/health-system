"""运行时系统配置仓库（SQLite ``system_config`` + ``Settings`` 回退）。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlmodel import Session

from app.adapters.llm import LlmRuntimeConfig
from app.config import Settings
from app.db.models import AthleteProfileRow, SystemConfigRow
from app.domain.training_profile import DEFAULT_GOAL_PRIORITIES, TrainingProfile
from app.storage._common import upsert_by_key

KEY_LLM = "llm"
KEY_TRAINING_PROFILE = "training_profile"
_PROFILE_ALLOWED_KEYS = frozenset({
    "equipment_tier", "has_pullup_bar", "pullup_stage", "pullup_hang_sec",
    "age", "sex", "lthr_bpm", "lt_pace_sec_per_km", "vo2max_field",
})


def get_config(session: Session, key: str) -> dict[str, Any] | None:
    row = session.get(SystemConfigRow, key)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else None


def set_config(session: Session, key: str, value: dict[str, Any]) -> dict[str, Any]:
    row = upsert_by_key(
        session,
        SystemConfigRow,
        {"key": key},
        {"value": dict(value), "updated_at": dt.datetime.now()},
    )
    return dict(row.value)


def _patch_profile(session: Session, patch: dict[str, Any]) -> dict[str, Any]:
    prev = get_config(session, KEY_TRAINING_PROFILE) or {}
    prev.update(patch)
    return set_config(session, KEY_TRAINING_PROFILE, prev)


def mask_secret(secret: str | None) -> str | None:
    s = (secret or "").strip()
    if not s:
        return None
    return "*" * len(s) if len(s) <= 8 else f"{s[:3]}***{s[-4:]}"


def get_latest_athlete_profile(session: Session) -> AthleteProfileRow | None:
    """统一读取最新一条 ``athlete_profile`` 记录（按评估时间与主键倒序）。"""
    from sqlmodel import select

    return session.exec(
        select(AthleteProfileRow).order_by(
            AthleteProfileRow.assessed_at.desc(),  # type: ignore[attr-defined]
            AthleteProfileRow.id.desc(),  # type: ignore[attr-defined]
        )
    ).first()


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
        model_reasoning=str(saved.get("model_reasoning") or settings.llm_model_reasoning).strip(),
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
    if clear_api_key:
        next_key = None
    elif api_key and api_key.strip():
        next_key = api_key.strip()
    else:
        next_key = prev.get("api_key")
    return set_config(
        session,
        KEY_LLM,
        {
            "provider": provider.strip() or "deepseek",
            "base_url": base_url.strip(),
            "model_daily": model_daily.strip(),
            "model_reasoning": model_reasoning.strip(),
            "api_key": next_key,
        },
    )


def effective_training_profile(session: Session | None, settings: Settings) -> TrainingProfile:
    """读取用户运动画像、心率靶区与哑铃档位参数。"""
    saved = (get_config(session, KEY_TRAINING_PROFILE) if session is not None else None) or {}
    max_hr = int(saved.get("hr_max_bpm") or getattr(settings, "hr_max_bpm", 180))
    rest_hr = int(saved.get("hr_rest_bpm") or getattr(settings, "hr_rest_bpm", 52))
    if max_hr <= rest_hr + 20:
        max_hr, rest_hr = 180, 52
    raw_weights = saved.get("dumbbell_weights_kg")
    weights = (
        tuple(sorted({round(float(w), 2) for w in raw_weights if float(w) > 0}))
        if isinstance(raw_weights, list) and raw_weights
        else tuple(settings.dumbbell_weights_kg)
    )
    opt_bool = lambda k, default: bool(saved[k]) if saved.get(k) is not None else default  # noqa: E731
    return TrainingProfile(
        max_hr=max_hr,
        rest_hr=rest_hr,
        age=int(saved.get("age") or 40),
        sex=str(saved.get("sex") or "male"),
        equipment_tier=str(saved.get("equipment_tier") or "tier1_home"),
        has_pullup_bar=opt_bool("has_pullup_bar", True),
        pullup_stage=int(saved.get("pullup_stage") or 1),
        pullup_hang_sec=int(saved["pullup_hang_sec"])
        if saved.get("pullup_hang_sec") is not None
        else 25,
        lthr_bpm=int(saved["lthr_bpm"]) if saved.get("lthr_bpm") is not None else None,
        lt_pace_sec_per_km=float(saved["lt_pace_sec_per_km"])
        if saved.get("lt_pace_sec_per_km") is not None
        else None,
        vo2max_field=float(saved["vo2max_field"])
        if saved.get("vo2max_field") is not None
        else None,
        dumbbell_weights_kg=weights or tuple(settings.dumbbell_weights_kg),
        dumbbell_is_pair=opt_bool("dumbbell_is_pair", bool(settings.dumbbell_is_pair)),
        weekly_days_min=int(saved.get("weekly_days_min") or 4),
        weekly_days_max=int(saved.get("weekly_days_max") or 5),
        session_min_minutes=int(saved.get("session_min_minutes") or 40),
        session_max_minutes=int(saved.get("session_max_minutes") or 60),
        goal_priorities=DEFAULT_GOAL_PRIORITIES,
    )


def save_hr_calibration(session: Session, *, hr_max_bpm: int, hr_rest_bpm: int) -> dict[str, int]:
    patch = {"hr_max_bpm": int(hr_max_bpm), "hr_rest_bpm": int(hr_rest_bpm)}
    _patch_profile(session, patch)
    return patch


def save_dumbbell_config(
    session: Session, *, weights_kg: list[float], is_pair: bool
) -> dict[str, Any]:
    patch = {
        "dumbbell_weights_kg": sorted({round(float(w), 2) for w in weights_kg}),
        "dumbbell_is_pair": bool(is_pair),
    }
    _patch_profile(session, patch)
    return patch


_PROFILE_NULLABLE_KEYS = {"lthr_bpm", "lt_pace_sec_per_km", "vo2max_field"}


def save_profile_settings(session: Session, **fields: Any) -> dict[str, Any]:
    """合并保存用户体质/器材/乳酸阈值配置项到 ``system_config``（允许显式置空可空字段）。"""
    clean = {
        k: v
        for k, v in fields.items()
        if k in _PROFILE_ALLOWED_KEYS and (v is not None or k in _PROFILE_NULLABLE_KEYS)
    }
    return _patch_profile(session, clean)
