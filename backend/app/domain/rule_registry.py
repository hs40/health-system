"""安全规则登记表：四级优先级规则族 P1–P4（唯一事实来源）。"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace as dataclasses_replace
from pathlib import Path
from typing import Any

from app.domain.recovery_templates import RECOVERY_TEMPLATES_BY_LEVEL
from app.domain.rule_specs import (
    HRV_BALANCED_STATUS,
    AIAuthority,
    Basis,
    RuleSpec,
    build_rules_dict,
    hrv_available,
    hrv_unbalanced,
)

__all__ = [
    "AIAuthority", "Basis", "HRV_BALANCED_STATUS", "RECOVERY_TEMPLATES_BY_LEVEL",
    "RISK_RULE_VERSION", "RULES", "RULE_VERSION", "RuleSpec", "ThresholdOverlayError",
    "active_rules", "effective_rules", "get_rule", "hrv_available", "hrv_unbalanced",
    "load_threshold_overlay", "ordered_specs", "reset_threshold_overlay_cache",
    "rules_for_priority",
]

RISK_RULE_VERSION = "2.3.0"  # 改动风控阈值/规则必须递增
RULE_VERSION = RISK_RULE_VERSION

ACWR_HIGH, ACWR_ELEVATED, ACWR_PROGRESS_LOW, ACWR_PROGRESS_HIGH = 1.5, 1.3, 0.8, 1.1
ACWR_STALE_WINDOW_DAYS, STREAK_REST_GUARD_DAYS = 3, 3
TSB_FATIGUE_THRESHOLD, MONOTONY_HIGH_THRESHOLD, MONOTONY_REST_THRESHOLD = -20.0, 2.0, 1.8

HRV_LOW_DELTA_MS, HRV_LOW_SIGMA_MULTIPLIER, HRV_STD_FLOOR_MS = 5.0, 1.0, 3.0
HRV_BALANCED_DAYS_FOR_PROGRESS = 3
SLEEP_SCORE_CRITICAL, SLEEP_SCORE_LOW, SLEEP_SCORE_GOOD = 50, 60, 75
SLEEP_HOURS_CRITICAL, SLEEP_HOURS_LOW, SLEEP_HOURS_GOOD = 5.0, 6.0, 7.0
BATTERY_CRITICAL, BATTERY_REST_SINGLE, BATTERY_GOOD = 40, 35, 75
RHR_CRITICAL_DELTA_BPM, RHR_REST_SINGLE_DELTA_BPM = 5.0, 10.0
RHR_ELEVATED_BPM, RHR_FLAT_TOLERANCE_BPM = 3, 1

READINESS_REST_THRESHOLD, READINESS_DOWNGRADE_THRESHOLD, READINESS_UPGRADE_THRESHOLD = 45, 65, 80
READINESS_MIN_DIMS, NIGHT_SHIFT_DAY0_MAX_MIN, SPO2_LOW_THRESHOLD = 2, 45, 80
WEIGHT_WEEKLY_MIN_DAYS, WEIGHT_WEEKLY_INFO_DELTA_KG, WEIGHT_WEEKLY_WARN_DELTA_KG = 3, 0.5, 1.0
BASELINE_WINDOW_DAYS, BASELINE_MIN_SAMPLES, BASELINE_SIGMA_MULTIPLIER = 28, 14, 1.0

RECOVERY_TEMPLATE_MIN_SEC, RECOVERY_TEMPLATE_MAX_SEC = 15 * 60, 20 * 60
RECOVERY_TEMPLATE_ZONE = "Z1"
RECOVERY_TEMPLATE_NOTE = (
    "休息：15–20min 轻度主动恢复（仰卧束角式/靠墙抬腿/延长呼气），零心血管负荷。"
)
PROGRESS_DURATION_PCT, PROGRESS_STRENGTH_PCT, PROGRESS_STRENGTH_REPS = (5, 10), (2.5, 5.0), (1, 2)

PRESCRIPTION_WARMUP_RATIO, PRESCRIPTION_COOLDOWN_RATIO = 0.10, 0.08
PRESCRIPTION_WARMUP_MAX_SEC, PRESCRIPTION_COOLDOWN_MAX_SEC = 600, 480
PRESCRIPTION_WARMUP_MIN_SEC, PRESCRIPTION_COOLDOWN_MIN_SEC = 120, 120
PRESCRIPTION_WARMUP_NAMES = {
    "running": "RAMP 慢跑与踝髋动态激活",
    "indoorCardio": "RAMP 原地踏步与关节动态激活",
    "strength": "RAMP 关节激活与肩髋 Prehab",
}
PRESCRIPTION_MAIN_NAMES = {
    "running": "主项有氧跑", "indoorCardio": "居家无器械徒手有氧循环", "strength": "主项力量训练",
}
PRESCRIPTION_COOLDOWN_NAME = "静态拉伸与延长呼气放松"
PRESCRIPTION_STRENGTH_SETS, PRESCRIPTION_STRENGTH_REPS, PRESCRIPTION_STRENGTH_REST_SEC = 3, 12, 75
STRENGTH_LATEST_END_TIME = "19:30"
STRENGTH_REST_MAX_STRENGTH_RANGE = (120, 240)
STRENGTH_REST_HYPERTROPHY_RANGE, STRENGTH_REST_ENDURANCE_RANGE = (60, 90), (30, 60)
STRENGTH_REST_MIN_SEC, STRENGTH_REST_MAX_SEC, STRENGTH_REST_MAX_ALLOWED_SEC = 30, 240, 300
STRENGTH_ANTI_INSOMNIA_NOTE = (
    "力量防失眠建议：日常可尽量安排在 19:30 前完成以利睡眠（预留 3–4h 让交感神经与核心体温回落），"
    "严禁连续两天安排力量训练或高强度跑次日力量，并避免连续 3 天及以上无休训练；"
    "最大力量主项组休 120–180s，减脂增肌/辅助动作组休 60–120s，肌耐力组休 30–60s。"
)
PRESCRIPTION_STRENGTH_EXERCISES = (
    "保加利亚分腿蹲", "单腿罗马尼亚硬拉", "双哑铃地板卧推",
    "单臂哑铃俯身划船", "站姿双哑铃推举", "单杠直臂死挂/引体向上",
)
PRESCRIPTION_FALLBACK_RATIONALE = (
    "处方步骤由系统按运动类型、时长与目标心率区间自动合成（RAMP 动态热身/主项/练后静态拉伸），"
    "主项目标区间来自本周计划登记的强度；可在设备上按当日体感微调。"
)
PRESCRIPTION_LLM_RATIONALE = "处方步骤来自 AI 生成的本周计划。"

RULES: dict[str, RuleSpec] = build_rules_dict(sys.modules[__name__])
_THRESHOLDS_FILENAME = "rule_thresholds.json"
_overlay_cache: dict[str, dict[str, Any]] | None = None


class ThresholdOverlayError(ValueError):
    """阈值覆盖文件格式或内容非法。"""


def load_threshold_overlay(path: Any) -> dict[str, dict[str, Any]]:
    file = Path(path)
    if not file.exists():
        return {}
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ThresholdOverlayError(f"无法读取 {file}：{exc}") from exc
    if not isinstance(raw, dict):
        raise ThresholdOverlayError(f"{file} 顶层应为对象 {{rule_id: {{k: v}}}}")
    if unknown := sorted(set(raw) - set(RULES)):
        raise ThresholdOverlayError(f"{file} 含未知规则 {unknown}；可用：{sorted(RULES)}")

    overlay: dict[str, dict[str, Any]] = {}
    for rid, patch in raw.items():
        if not isinstance(patch, dict):
            raise ThresholdOverlayError(f"{file} 的 {rid} 应为对象，实际 {type(patch).__name__}")
        spec = RULES[rid]
        if bad := sorted(set(patch) - set(spec.thresholds)):
            raise ThresholdOverlayError(
                f"{file} 的 {rid} 含未知阈值键 {bad}；可用：{sorted(spec.thresholds)}"
            )
        for key, value in patch.items():
            default = spec.thresholds[key]
            if isinstance(default, bool) != isinstance(value, bool):
                raise ThresholdOverlayError(f"{file} 的 {rid}.{key} 类型与默认值不符")
            if not isinstance(value, type(default)):
                raise ThresholdOverlayError(
                    f"{file} 的 {rid}.{key} 应为 {type(default).__name__}，"
                    f"实际 {type(value).__name__}"
                )
        overlay[rid] = dict(patch)
    return overlay


def effective_rules() -> dict[str, RuleSpec]:
    global _overlay_cache
    if _overlay_cache is None:
        cfg_path = os.getenv("RULE_THRESHOLDS_FILE")
        _overlay_cache = load_threshold_overlay(
            Path(cfg_path) if cfg_path else Path("../data") / _THRESHOLDS_FILENAME
        )
    if not _overlay_cache:
        return dict(RULES)
    return {
        rid: (
            dataclasses_replace(spec, thresholds={**spec.thresholds, **patch})
            if (patch := _overlay_cache.get(rid)) else spec
        )
        for rid, spec in RULES.items()
    }


def reset_threshold_overlay_cache() -> None:
    global _overlay_cache
    _overlay_cache = None


def ordered_specs() -> tuple[RuleSpec, ...]:
    return tuple(effective_rules().values())


active_rules = effective_rules


def get_rule(rule_id: str) -> RuleSpec:
    return effective_rules()[rule_id]


def rules_for_priority(priority: str) -> list[RuleSpec]:
    return [r for r in RULES.values() if r.priority == priority]
