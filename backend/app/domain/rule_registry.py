"""安全规则登记表：**四级优先级规则族 P1–P4**（v4.0 统一单一事实来源）。

所有阈值常量、规则定义与 ``data/rule_thresholds.json`` 运行时覆盖机制均由本模块统一对外暴露；
具体 ``RuleSpec`` 定义拆至 ``rule_specs.py``，准备度评分拆至 ``readiness.py``。
"""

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
    "AIAuthority",
    "Basis",
    "HRV_BALANCED_STATUS",
    "RECOVERY_TEMPLATES_BY_LEVEL",
    "RISK_RULE_VERSION",
    "RULES",
    "RULE_VERSION",
    "RuleSpec",
    "ThresholdOverlayError",
    "active_rules",
    "effective_rules",
    "get_rule",
    "hrv_available",
    "hrv_unbalanced",
    "load_threshold_overlay",
    "ordered_specs",
    "reset_threshold_overlay_cache",
    "rules_for_priority",
]

# ============================================================
# 规则版本
# ============================================================
# 2026-12-07 v4.2：移除夜间最低血氧硬风控规则；HRV 降级阈值升级为 1.0 倍个人 28 天标准差；
# 新增高单一性叠加连续训练主动插休护栏
RISK_RULE_VERSION = "1.2.0"
RULE_VERSION = RISK_RULE_VERSION
"""四级优先级规则族与统一调课引擎版本（v4.0 唯一事实来源）。"""

# ============================================================
# 阈值集中定义（唯一事实来源）
# ============================================================

# —— 负荷（ACWR / TSB）——
ACWR_HIGH = 1.5
ACWR_ELEVATED = 1.3
ACWR_PROGRESS_LOW = 0.8
ACWR_PROGRESS_HIGH = 1.1
ACWR_STALE_WINDOW_DAYS = 3
TSB_FATIGUE_THRESHOLD = -20.0
MONOTONY_HIGH_THRESHOLD = 2.0
MONOTONY_REST_THRESHOLD = 1.8
STREAK_REST_GUARD_DAYS = 3

# —— HRV ——
HRV_LOW_DELTA_MS = 5.0
HRV_LOW_SIGMA_MULTIPLIER = 1.0
HRV_STD_FLOOR_MS = 3.0
HRV_BALANCED_DAYS_FOR_PROGRESS = 3

# —— 睡眠 ——
SLEEP_SCORE_CRITICAL = 50
SLEEP_SCORE_LOW = 60
SLEEP_SCORE_GOOD = 75
SLEEP_HOURS_CRITICAL = 5.0
SLEEP_HOURS_LOW = 6.0
SLEEP_HOURS_GOOD = 7.0

# —— 身体电量（醒时值）——
BATTERY_CRITICAL = 40
BATTERY_REST_SINGLE = 35
BATTERY_GOOD = 75

# —— 静息心率 ——
RHR_CRITICAL_DELTA_BPM = 5.0
RHR_REST_SINGLE_DELTA_BPM = 10.0
RHR_ELEVATED_BPM = 3
RHR_FLAT_TOLERANCE_BPM = 1

# —— 准备度分数与夜班 Day 0 上限 ——
READINESS_REST_THRESHOLD = 45
READINESS_DOWNGRADE_THRESHOLD = 65
READINESS_UPGRADE_THRESHOLD = 80
READINESS_MIN_DIMS = 2
NIGHT_SHIFT_DAY0_MAX_MIN = 45

# —— 周均体重温和预警（纯提醒不锁课）——
WEIGHT_WEEKLY_MIN_DAYS = 3
WEIGHT_WEEKLY_INFO_DELTA_KG = 0.5
WEIGHT_WEEKLY_WARN_DELTA_KG = 1.0

# —— 基线窗口 ——
BASELINE_WINDOW_DAYS = 28
BASELINE_MIN_SAMPLES = 14
BASELINE_SIGMA_MULTIPLIER = 1.0

# —— 降级叠加下限 & 恢复日模板 ——
RECOVERY_TEMPLATE_MIN_SEC = 15 * 60
RECOVERY_TEMPLATE_MAX_SEC = 20 * 60
RECOVERY_TEMPLATE_ZONE = "Z1"
RECOVERY_TEMPLATE_NOTE = (
    "休息：15–20min 轻度主动恢复（仰卧束角式/靠墙抬腿/延长呼气），零心血管负荷。"
)

# —— P3 加量幅度 ——
PROGRESS_DURATION_PCT = (5, 10)
PROGRESS_STRENGTH_PCT = (2.5, 5.0)
PROGRESS_STRENGTH_REPS = (1, 2)

# —— 周计划处方步骤模板 ——
PRESCRIPTION_WARMUP_RATIO = 0.10
PRESCRIPTION_COOLDOWN_RATIO = 0.08
PRESCRIPTION_WARMUP_MAX_SEC = 600
PRESCRIPTION_COOLDOWN_MAX_SEC = 480
PRESCRIPTION_WARMUP_MIN_SEC = 120
PRESCRIPTION_COOLDOWN_MIN_SEC = 120
PRESCRIPTION_WARMUP_NAMES = {
    "running": "RAMP 慢跑与踝髋动态激活",
    "indoorCardio": "RAMP 原地踏步与关节动态激活",
    "strength": "RAMP 关节激活与肩髋 Prehab",
}
PRESCRIPTION_MAIN_NAMES = {
    "running": "主项有氧跑",
    "indoorCardio": "居家无器械徒手有氧循环",
    "strength": "主项力量训练",
}
PRESCRIPTION_COOLDOWN_NAME = "静态拉伸与延长呼气放松"

PRESCRIPTION_STRENGTH_SETS = 3
PRESCRIPTION_STRENGTH_REPS = 12
PRESCRIPTION_STRENGTH_REST_SEC = 75
STRENGTH_LATEST_END_TIME = "19:30"
STRENGTH_REST_MAX_STRENGTH_RANGE = (120, 240)
STRENGTH_REST_HYPERTROPHY_RANGE = (60, 90)
STRENGTH_REST_ENDURANCE_RANGE = (30, 60)
STRENGTH_REST_MIN_SEC = 30
STRENGTH_REST_MAX_SEC = 240
STRENGTH_REST_MAX_ALLOWED_SEC = 300
STRENGTH_ANTI_INSOMNIA_NOTE = (
    "力量防失眠提示：工作日须于 19:30 前完课（预留 3–4h 让交感神经与核心体温回落），"
    "严禁连续两天安排力量训练或高强度跑次日力量，并避免连续 3 天及以上无休训练；"
    "最大力量主项组休 120–180s，减脂增肌/辅助动作组休 90–120s，控制均心率 < 110 bpm。"
)
SPO2_LOW_THRESHOLD = 80
PRESCRIPTION_STRENGTH_EXERCISES = (
    "保加利亚分腿蹲",
    "单腿罗马尼亚硬拉",
    "双哑铃地板卧推",
    "单臂哑铃俯身划船",
    "站姿双哑铃推举",
    "单杠直臂死挂/引体向上",
)
PRESCRIPTION_FALLBACK_RATIONALE = (
    "处方步骤由系统按运动类型、时长与目标心率区间自动合成（RAMP 动态热身/主项/练后静态拉伸），"
    "主项目标区间来自本周计划登记的强度；可在设备上按当日体感微调。"
)
PRESCRIPTION_LLM_RATIONALE = "处方步骤来自 AI 生成的本周计划。"

# 规则实例表（构造自本模块唯一常量源）
RULES: dict[str, RuleSpec] = build_rules_dict(sys.modules[__name__])

# ============================================================
# 候选阈值外置
# ============================================================
_THRESHOLDS_FILENAME = "rule_thresholds.json"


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

    unknown_rules = sorted(set(raw) - set(RULES))
    if unknown_rules:
        raise ThresholdOverlayError(
            f"{file} 含未知规则 {unknown_rules}；可用：{sorted(RULES)}"
        )

    overlay: dict[str, dict[str, Any]] = {}
    for rule_id, patch in raw.items():
        if not isinstance(patch, dict):
            raise ThresholdOverlayError(
                f"{file} 的 {rule_id} 应为对象，实际 {type(patch).__name__}"
            )
        spec = RULES[rule_id]
        unknown_keys = sorted(set(patch) - set(spec.thresholds))
        if unknown_keys:
            raise ThresholdOverlayError(
                f"{file} 的 {rule_id} 含未知阈值键 {unknown_keys}；"
                f"可用：{sorted(spec.thresholds)}"
            )
        for key, value in patch.items():
            default = spec.thresholds[key]
            if isinstance(default, bool) != isinstance(value, bool):
                raise ThresholdOverlayError(f"{file} 的 {rule_id}.{key} 类型与默认值不符")
            if not isinstance(value, type(default)):
                raise ThresholdOverlayError(
                    f"{file} 的 {rule_id}.{key} 应为 {type(default).__name__}，"
                    f"实际 {type(value).__name__}"
                )
        overlay[rule_id] = dict(patch)
    return overlay


_overlay_cache: dict[str, dict[str, Any]] | None = None


def effective_rules() -> dict[str, RuleSpec]:
    global _overlay_cache
    if _overlay_cache is None:
        configured = os.getenv("RULE_THRESHOLDS_FILE")
        path = Path(configured) if configured else Path("../data") / _THRESHOLDS_FILENAME
        _overlay_cache = load_threshold_overlay(path)

    if not _overlay_cache:
        return dict(RULES)

    out: dict[str, RuleSpec] = {}
    for rule_id, spec in RULES.items():
        patch = _overlay_cache.get(rule_id)
        if not patch:
            out[rule_id] = spec
        else:
            out[rule_id] = dataclasses_replace(
                spec, thresholds={**spec.thresholds, **patch}
            )
    return out


def reset_threshold_overlay_cache() -> None:
    global _overlay_cache
    _overlay_cache = None


def ordered_specs() -> tuple[RuleSpec, ...]:
    return tuple(effective_rules().values())


def active_rules() -> dict[str, RuleSpec]:
    return effective_rules()


def get_rule(rule_id: str) -> RuleSpec:
    return effective_rules()[rule_id]


def rules_for_priority(priority: str) -> list[RuleSpec]:
    return [r for r in RULES.values() if r.priority == priority]
