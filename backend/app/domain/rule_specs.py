"""四级优先级规则族规范定义（从 ``rule_registry.py`` 拆出以保持单模块紧凑，纯函数无 IO）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain.readiness import compute_readiness_score
from app.schemas.enums import DataState


class Basis(StrEnum):
    MEDICAL = "medical"
    SPORT_SCIENCE = "sport_science"
    DEVICE = "device"
    BUSINESS = "business"
    INFERRED = "inferred"


class AIAuthority(StrEnum):
    NONE = "none"
    ANNOTATE = "annotate"


@dataclass(slots=True, frozen=True)
class RuleSpec:
    """一条优先级规则的结构化定义。"""

    rule_id: str
    priority: str
    title: str
    basis: Basis
    basis_note: str
    indicators: tuple[str, ...]
    trigger: str
    exceptions: str
    action: str
    ai_authority: AIAuthority
    version: str
    thresholds: dict = field(default_factory=dict)
    hard_block_generate: bool = False
    hard_block_upload: bool = False
    adjust_intensity: bool = False
    adjust_volume: bool = False
    condition: Callable[[Any, DataState, dict], bool] | None = None
    reason: Callable[[Any, dict], str] | None = None
    params: dict = field(default_factory=dict)


_HRV_UNAVAILABLE = {"NONE", "none", ""}
HRV_BALANCED_STATUS = "BALANCED"


def hrv_available(status: str | None) -> bool:
    return status is not None and status not in _HRV_UNAVAILABLE


def hrv_unbalanced(status: str | None) -> bool:
    return hrv_available(status) and status != HRV_BALANCED_STATUS


def _p1_load_hrv(inp: Any, state: DataState, th: dict) -> bool:
    return (
        inp.acwr_ratio is not None
        and inp.acwr_ratio > th["acwr_high"]
        and hrv_unbalanced(inp.hrv_status)
    )


def _p1_load_hrv_reason(inp: Any, th: dict) -> str:
    return (
        f"负荷过高（ACWR {inp.acwr_ratio:.2f} > {th['acwr_high']}）"
        f"且 HRV 未处于平衡态（{inp.hrv_status}）"
    )


def _p1_sleep_battery(inp: Any, state: DataState, th: dict) -> bool:
    return (
        inp.sleep_score is not None
        and inp.body_battery_morning is not None
        and inp.sleep_score < th["sleep_critical"]
        and inp.body_battery_morning < th["battery_critical"]
    )


def _p1_sleep_battery_reason(inp: Any, th: dict) -> str:
    return (
        f"睡眠得分极低（{inp.sleep_score} < {th['sleep_critical']}）"
        f"且晨起电量极低（{inp.body_battery_morning} < {th['battery_critical']}）"
    )


def _p1_sleep_critical(inp: Any, state: DataState, th: dict) -> bool:
    return inp.sleep_score is not None and inp.sleep_score < th["sleep_critical"]


def _p1_sleep_critical_reason(inp: Any, th: dict) -> str:
    return f"睡眠评分极低（{inp.sleep_score} < {th['sleep_critical']}）：强制休息"


def _p1_battery_critical(inp: Any, state: DataState, th: dict) -> bool:
    return inp.body_battery_morning is not None and inp.body_battery_morning < th["battery_single"]


def _p1_battery_critical_reason(inp: Any, th: dict) -> str:
    return f"晨起身体电量过低（{inp.body_battery_morning} < {th['battery_single']}）：强制休息"


def _p1_sleep_hours(inp: Any, state: DataState, th: dict) -> bool:
    sh = getattr(inp, "sleep_hours", None)
    return sh is not None and sh < th["sleep_hours_critical"]


def _p1_sleep_hours_reason(inp: Any, th: dict) -> str:
    return f"睡眠时长严重不足（{inp.sleep_hours:.1f}h < {th['sleep_hours_critical']}h）：强制休息"


def _p1_rhr_critical(inp: Any, state: DataState, th: dict) -> bool:
    if (
        inp.rhr_today is None
        or inp.rhr_baseline is None
        or not getattr(inp, "rhr_baseline_mature", True)
    ):
        return False
    delta = inp.rhr_today - inp.rhr_baseline
    if delta >= th["rhr_single_delta"]:
        return True
    hrv_low_upper = getattr(inp, "hrv_low_upper", None)
    return (
        delta >= th["rhr_critical_delta"]
        and inp.hrv_last_night_avg is not None
        and hrv_low_upper is not None
        and inp.hrv_last_night_avg < hrv_low_upper
    )


def _p1_rhr_critical_reason(inp: Any, th: dict) -> str:
    delta = inp.rhr_today - inp.rhr_baseline
    return f"静息心率显著飙升（+{delta:.1f} bpm）：副交感恢复严重受阻，强制休息"


def _p1_pain(inp: Any, state: DataState, th: dict) -> bool:
    return bool(getattr(inp, "pain_warning_flag", False))


def _p1_pain_reason(inp: Any, th: dict) -> str:
    return "痛症/发热红线预警触发：停止常规训练，进入零负荷恢复模板"


def _p1_readiness(inp: Any, state: DataState, th: dict) -> bool:
    score, _, dims = compute_readiness_score(inp)
    return score is not None and dims >= th["min_dims"] and score < th["rest_threshold"]


def _p1_readiness_reason(inp: Any, th: dict) -> str:
    score, _, _ = compute_readiness_score(inp)
    return f"综合准备度评分过低（{score} < {th['rest_threshold']}）：强制休息"


def _p1_monotony_streak(inp: Any, state: DataState, th: dict) -> bool:
    mono = getattr(inp, "monotony_7d", None)
    streak = int(getattr(inp, "training_streak_days", 0) or 0)
    if mono is None:
        return False
    return (
        mono >= th["monotony_rest"] and streak >= th["streak_guard_days"]
    ) or (mono >= th["monotony_high"] and streak >= th["streak_high_days"])


def _p1_monotony_streak_reason(inp: Any, th: dict) -> str:
    streak = int(getattr(inp, "training_streak_days", 0) or 0)
    return (
        f"连续训练 {streak} 天且周负荷单一性过高"
        f"（Monotony={inp.monotony_7d:.2f}）：主动插休恢复，防止交感亢奋失眠"
    )


def _p2_load(inp: Any, state: DataState, th: dict) -> bool:
    return inp.acwr_ratio is not None and inp.acwr_ratio >= th["acwr_elevated"]


def _p2_load_reason(inp: Any, th: dict) -> str:
    return f"负荷偏高（ACWR {inp.acwr_ratio:.2f} ≥ {th['acwr_elevated']}）：容量减半"


def _p2_tsb(inp: Any, state: DataState, th: dict) -> bool:
    tsb = getattr(inp, "tsb", None)
    return tsb is not None and tsb < th["tsb_threshold"]


def _p2_tsb_reason(inp: Any, th: dict) -> str:
    return f"累计疲劳较深（TSB {inp.tsb:.1f} < {th['tsb_threshold']}）：容量减半"


def _p2_monotony(inp: Any, state: DataState, th: dict) -> bool:
    monotony = getattr(inp, "monotony_7d", None)
    return monotony is not None and monotony >= th["monotony_threshold"]


def _p2_monotony_reason(inp: Any, th: dict) -> str:
    return (
        f"周负荷单一性过高（Monotony {inp.monotony_7d:.2f} ≥ {th['monotony_threshold']:.1f}）："
        "主动减荷插入恢复"
    )


def _hrv_effective_delta(inp: Any, th: dict) -> tuple[float, bool]:
    """计算 HRV 降级阈值：个人 28 天基线成熟且有标准差时取 1.0×SD，否则回退固定差值。"""
    std = getattr(inp, "hrv_baseline_std", None)
    mature = getattr(inp, "hrv_baseline_mature", True)
    if mature and std is not None:
        eff_std = max(float(std), float(th.get("std_floor_ms", 3.0)))
        return eff_std * float(th.get("sigma_multiplier", 1.0)), True
    return float(th.get("delta_ms", 5.0)), False


def _p2_hrv(inp: Any, state: DataState, th: dict) -> bool:
    delta, _ = _hrv_effective_delta(inp, th)
    if (
        inp.hrv_last_night_avg is not None
        and inp.hrv_baseline is not None
        and inp.hrv_last_night_avg < inp.hrv_baseline - delta
    ):
        return True
    hrv_low_upper = getattr(inp, "hrv_low_upper", None)
    if (
        inp.hrv_last_night_avg is not None
        and hrv_low_upper is not None
        and inp.hrv_last_night_avg < hrv_low_upper
    ):
        return True
    return str(inp.hrv_status or "").upper() in ("LOW", "UNBALANCED")


def _p2_hrv_reason(inp: Any, th: dict) -> str:
    if inp.hrv_last_night_avg is not None and inp.hrv_baseline is not None:
        delta, used_sd = _hrv_effective_delta(inp, th)
        if used_sd:
            mult = float(th.get("sigma_multiplier", 1.0))
            return (
                f"HRV 低于个人基线（{inp.hrv_last_night_avg:.1f} < "
                f"{inp.hrv_baseline:.1f} - {mult:.1f}σ({delta:.1f}ms)）：强度减量"
            )
        return (
            f"HRV 低于基线（{inp.hrv_last_night_avg:.1f} < "
            f"{inp.hrv_baseline:.1f} - {delta:.1f}）：强度减量"
        )
    return f"HRV 未平衡（{inp.hrv_status}）：强度减量"


def _p2_sleep(inp: Any, state: DataState, th: dict) -> bool:
    sh = getattr(inp, "sleep_hours", None)
    return (inp.sleep_score is not None and inp.sleep_score < th["sleep_low"]) or (
        sh is not None and sh < th["sleep_hours_low"]
    )


def _p2_sleep_reason(inp: Any, th: dict) -> str:
    if inp.sleep_score is not None and inp.sleep_score < th["sleep_low"]:
        return f"睡眠得分偏低（{inp.sleep_score} < {th['sleep_low']}）：强度减量"
    return f"睡眠时长偏短（{inp.sleep_hours:.1f}h < {th['sleep_hours_low']}h）：强度减量"


def _p2_rhr(inp: Any, state: DataState, th: dict) -> bool:
    return (
        inp.rhr_today is not None
        and inp.rhr_baseline is not None
        and getattr(inp, "rhr_baseline_mature", True)
        and inp.rhr_today >= inp.rhr_baseline + th["elevated_bpm"]
    )


def _p2_rhr_reason(inp: Any, th: dict) -> str:
    return (
        f"静息心率升高（{inp.rhr_today} ≥ {inp.rhr_baseline:.1f} + {th['elevated_bpm']}）：强度减量"
    )


def _p2_readiness(inp: Any, state: DataState, th: dict) -> bool:
    score, _, dims = compute_readiness_score(inp)
    return (
        score is not None
        and dims >= th["min_dims"]
        and th["rest_threshold"] <= score < th["downgrade_threshold"]
    )


def _p2_readiness_reason(inp: Any, th: dict) -> str:
    score, _, _ = compute_readiness_score(inp)
    return f"综合准备度偏低（{score} < {th['downgrade_threshold']}）：减量再生"


def _p3_progress(inp: Any, state: DataState, th: dict) -> bool:
    if state is not DataState.FULL:
        return False
    if getattr(inp, "alcohol_prev", False) or getattr(inp, "is_night_shift_yesterday", False):
        return False
    sh = getattr(inp, "sleep_hours", None)
    if sh is not None and sh < th["sleep_hours_good"]:
        return False
    score, _, _ = compute_readiness_score(inp)
    if score is not None and score < th["readiness_upgrade"]:
        return False
    return (
        inp.acwr_ratio is not None
        and th["acwr_low"] <= inp.acwr_ratio <= th["acwr_high"]
        and inp.hrv_balanced_streak >= th["balanced_days"]
        and inp.sleep_score is not None
        and inp.sleep_score >= th["sleep_good"]
        and inp.body_battery_morning is not None
        and inp.body_battery_morning >= th["battery_good"]
        and inp.rhr_today is not None
        and inp.rhr_baseline is not None
        and inp.rhr_today <= inp.rhr_baseline + th["rhr_tolerance_bpm"]
    )


def _p3_progress_reason(inp: Any, th: dict) -> str:
    return (
        f"负荷适宜（ACWR {inp.acwr_ratio:.2f}，{th['acwr_low']}~{th['acwr_high']}）+ "
        f"HRV 连续 {inp.hrv_balanced_streak} 天平衡 + "
        f"睡眠 {inp.sleep_score} + 电量 {inp.body_battery_morning} + "
        f"RHR {inp.rhr_today} 不高于基线：可加量"
    )


def build_rules_dict(cfg: Any) -> dict[str, RuleSpec]:
    """根据 ``rule_registry`` 常量构造完整 ``RULES`` 注册表。"""
    v = cfg.RULE_VERSION
    return {
        "P1-LOAD-HRV": RuleSpec(
            rule_id="P1-LOAD-HRV",
            priority="P1",
            title="负荷过高 + HRV 不平衡",
            basis=Basis.SPORT_SCIENCE,
            basis_note=(
                "ACWR 超过 1.5 表示急性负荷相对慢性负荷显著偏高，"
                "叠加 HRV 非平衡态说明恢复不足。阈值为用户给定候选值。"
            ),
            indicators=("acwr_ratio", "hrv_status"),
            trigger=f"acwr_ratio > {cfg.ACWR_HIGH} 且 hrv_status != {cfg.HRV_BALANCED_STATUS}",
            exceptions="acwr_ratio 缺失 → 不判定；沿用值（acwr_stale）仍可触发",
            action="休息：不生成常规计划、不上传，输出 15–20min 轻度恢复日模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={"acwr_high": cfg.ACWR_HIGH, "balanced_status": cfg.HRV_BALANCED_STATUS},
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_load_hrv,
            reason=_p1_load_hrv_reason,
        ),
        "P1-SLEEP-BATTERY": RuleSpec(
            rule_id="P1-SLEEP-BATTERY",
            priority="P1",
            title="睡眠极差 + 晨起电量极低",
            basis=Basis.SPORT_SCIENCE,
            basis_note="睡眠得分与晨起身体电量同时处于低位，表示夜间恢复严重不足。阈值为用户给定候选值。",
            indicators=("sleep_score", "body_battery_morning"),
            trigger=(
                f"sleep_score < {cfg.SLEEP_SCORE_CRITICAL} 且 "
                f"body_battery_morning < {cfg.BATTERY_CRITICAL}"
            ),
            exceptions="任一项缺失 → 交由单维度规则判定",
            action="休息：输出 15–20min 零负荷副交感恢复模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "sleep_critical": cfg.SLEEP_SCORE_CRITICAL,
                "battery_critical": cfg.BATTERY_CRITICAL,
            },
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_sleep_battery,
            reason=_p1_sleep_battery_reason,
        ),
        "P1-SLEEP-CRITICAL": RuleSpec(
            rule_id="P1-SLEEP-CRITICAL",
            priority="P1",
            title="睡眠评分极低（<50）",
            basis=Basis.DEVICE,
            basis_note="统一蓝图 §9.1：sleep_score < 50 单项极差即进入 P1 休息保护。",
            indicators=("sleep_score",),
            trigger=f"sleep_score < {cfg.SLEEP_SCORE_CRITICAL}",
            exceptions="缺失不判定",
            action="休息：输出 P1 零负荷副交感恢复模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={"sleep_critical": cfg.SLEEP_SCORE_CRITICAL},
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_sleep_critical,
            reason=_p1_sleep_critical_reason,
        ),
        "P1-BATTERY-CRITICAL": RuleSpec(
            rule_id="P1-BATTERY-CRITICAL",
            priority="P1",
            title="晨起身体电量过低（<35）",
            basis=Basis.DEVICE,
            basis_note="统一蓝图 §9.1：body_battery_morning < 35 单项过低即进入 P1 休息保护。",
            indicators=("body_battery_morning",),
            trigger=f"body_battery_morning < {cfg.BATTERY_REST_SINGLE}",
            exceptions="缺失不判定",
            action="休息：输出 P1 零负荷副交感恢复模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={"battery_single": cfg.BATTERY_REST_SINGLE},
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_battery_critical,
            reason=_p1_battery_critical_reason,
        ),
        "P1-SLEEP-HOURS": RuleSpec(
            rule_id="P1-SLEEP-HOURS",
            priority="P1",
            title="睡眠时长严重不足（<5.0h）",
            basis=Basis.SPORT_SCIENCE,
            basis_note="依据 [Rountree, 第2章] 底线阈值：夜间有效睡眠 <5.0h 认知与代谢修复失衡。",
            indicators=("sleep_hours",),
            trigger=f"sleep_hours < {cfg.SLEEP_HOURS_CRITICAL}",
            exceptions="缺失不判定",
            action="休息：输出 P1 零负荷副交感恢复模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={"sleep_hours_critical": cfg.SLEEP_HOURS_CRITICAL},
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_sleep_hours,
            reason=_p1_sleep_hours_reason,
        ),
        "P1-RHR-CRITICAL": RuleSpec(
            rule_id="P1-RHR-CRITICAL",
            priority="P1",
            title="静息心率剧烈升高",
            basis=Basis.SPORT_SCIENCE,
            basis_note="依据 [Rountree]：RHR 升高 >=5 bpm 且 HRV 跌破低区，或 RHR 飙升 >=10 bpm。",
            indicators=("rhr_today", "rhr_baseline", "hrv_last_night_avg"),
            trigger=(
                f"rhr_delta >= {cfg.RHR_CRITICAL_DELTA_BPM}+HRV低 "
                f"或 >= {cfg.RHR_REST_SINGLE_DELTA_BPM}"
            ),
            exceptions="RHR 或基线缺失不判定",
            action="休息：输出 P1 零负荷副交感恢复模板",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "rhr_critical_delta": cfg.RHR_CRITICAL_DELTA_BPM,
                "rhr_single_delta": cfg.RHR_REST_SINGLE_DELTA_BPM,
            },
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_rhr_critical,
            reason=_p1_rhr_critical_reason,
        ),
        "P1-PAIN": RuleSpec(
            rule_id="P1-PAIN",
            priority="P1",
            title="痛症或全身发热红线",
            basis=Basis.SPORT_SCIENCE,
            basis_note="依据 [Rountree] 颈部以下症状及局部关节/韧带锐痛红线。",
            indicators=("pain_warning_flag",),
            trigger="pain_warning_flag == True",
            exceptions="默认 False",
            action="休息：禁止训练，立即休整排查",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={},
            hard_block_generate=True,
            hard_block_upload=True,
            condition=_p1_pain,
            reason=_p1_pain_reason,
        ),
        "P1-READINESS": RuleSpec(
            rule_id="P1-READINESS", priority="P1", title="综合准备度评分过低（<45）",
            basis=Basis.INFERRED,
            basis_note="候选值：仅在可用恢复维度 >= 2 项且 Readiness < 45 时闭环触发 P1。",
            indicators=("sleep_score", "hrv_status", "rhr_today", "body_battery_morning"),
            trigger=(
                f"dims >= {cfg.READINESS_MIN_DIMS} 且 "
                f"readiness < {cfg.READINESS_REST_THRESHOLD}"
            ),
            exceptions="可用维度 < 2 不判定", action="休息：输出 P1 零负荷恢复模板",
            ai_authority=AIAuthority.NONE, version=v,
            thresholds={
                "rest_threshold": cfg.READINESS_REST_THRESHOLD,
                "min_dims": cfg.READINESS_MIN_DIMS,
            },
            hard_block_generate=True, hard_block_upload=True,
            condition=_p1_readiness, reason=_p1_readiness_reason,
        ),
        "P1-MONOTONY-STREAK": RuleSpec(
            rule_id="P1-MONOTONY-STREAK", priority="P1", title="连续训练 + 周负荷单一性过高插休",
            basis=Basis.SPORT_SCIENCE,
            basis_note="高单一性叠加连续训练易致交感亢奋与失眠，强制主动插休恢复。",
            indicators=("monotony_7d", "training_streak_days"),
            trigger=(
                f"(monotony_7d >= {cfg.MONOTONY_REST_THRESHOLD} "
                f"且 streak >= {cfg.STREAK_REST_GUARD_DAYS}) "
                f"或 (monotony_7d >= {cfg.MONOTONY_HIGH_THRESHOLD} 且 streak >= 2)"
            ),
            exceptions="monotony_7d 缺失或连续训练天数不足不判定",
            action="休息：主动插休，输出 P1 恢复模板",
            ai_authority=AIAuthority.NONE, version=v,
            thresholds={
                "monotony_rest": cfg.MONOTONY_REST_THRESHOLD,
                "streak_guard_days": cfg.STREAK_REST_GUARD_DAYS,
                "monotony_high": cfg.MONOTONY_HIGH_THRESHOLD,
                "streak_high_days": 2,
            },
            hard_block_generate=True, hard_block_upload=True,
            condition=_p1_monotony_streak, reason=_p1_monotony_streak_reason,
        ),
        "P2-LOAD": RuleSpec(
            rule_id="P2-LOAD",
            priority="P2",
            title="负荷偏高 → 容量减半",
            basis=Basis.SPORT_SCIENCE,
            basis_note="ACWR 进入 1.3–1.5 区间：总量偏高，降低容量以抑制负荷继续累积。",
            indicators=("acwr_ratio",),
            trigger=f"{cfg.ACWR_ELEVATED} ≤ acwr_ratio ≤ {cfg.ACWR_HIGH}",
            exceptions="acwr_ratio 缺失不判定",
            action="降级：容量减半，可生成但不上传",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={"acwr_elevated": cfg.ACWR_ELEVATED, "acwr_high": cfg.ACWR_HIGH},
            hard_block_upload=True,
            adjust_volume=True,
            condition=_p2_load,
            reason=_p2_load_reason,
        ),
        "P2-TSB": RuleSpec(
            rule_id="P2-TSB", priority="P2", title="累计疲劳较深（TSB < -20）",
            basis=Basis.SPORT_SCIENCE,
            basis_note="双因素模型体能-疲劳差低于 -20.0，主动减载防止非功能性过度疲劳。",
            indicators=("tsb",), trigger=f"tsb < {cfg.TSB_FATIGUE_THRESHOLD}",
            exceptions="缺失不判定", action="降级：容量减半，可生成但不上传",
            ai_authority=AIAuthority.NONE, version=v,
            thresholds={"tsb_threshold": cfg.TSB_FATIGUE_THRESHOLD},
            hard_block_upload=True, adjust_volume=True,
            condition=_p2_tsb, reason=_p2_tsb_reason,
        ),
        "P2-MONOTONY": RuleSpec(
            rule_id="P2-MONOTONY", priority="P2", title="周负荷单一性过高（Monotony >= 2.0）",
            basis=Basis.SPORT_SCIENCE,
            basis_note=(
                "Foster 7 日负荷单一性达到或超过 2.0，"
                "提示缺乏高低波浪调节与恢复日，需主动减荷。"
            ),
            indicators=("monotony_7d",), trigger=f"monotony_7d >= {cfg.MONOTONY_HIGH_THRESHOLD}",
            exceptions="缺失不判定", action="降级：容量减半，可生成但不上传",
            ai_authority=AIAuthority.NONE, version=v,
            thresholds={"monotony_threshold": cfg.MONOTONY_HIGH_THRESHOLD},
            hard_block_upload=True, adjust_volume=True,
            condition=_p2_monotony, reason=_p2_monotony_reason,
        ),
        "P2-HRV": RuleSpec(
            rule_id="P2-HRV",
            priority="P2",
            title="HRV 显著低于基线 → 强度减量",
            basis=Basis.SPORT_SCIENCE,
            basis_note=(
                "HRV 低于近 28 天基线 1.0 倍个人标准差（未成熟时回退 5ms）、"
                "跌破个人下限或非平衡状态。"
            ),
            indicators=("hrv_last_night_avg", "hrv_baseline", "hrv_baseline_std", "hrv_status"),
            trigger=(
                f"hrv_last_night_avg < hrv_baseline - {cfg.HRV_LOW_SIGMA_MULTIPLIER:.1f}σ"
                " 或 非平衡"
            ),
            exceptions="全缺失不判定",
            action="降级：强度减量，可生成但不上传",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "delta_ms": cfg.HRV_LOW_DELTA_MS,
                "sigma_multiplier": cfg.HRV_LOW_SIGMA_MULTIPLIER,
                "std_floor_ms": cfg.HRV_STD_FLOOR_MS,
                "window_days": cfg.BASELINE_WINDOW_DAYS,
            },
            hard_block_upload=True,
            adjust_intensity=True,
            condition=_p2_hrv,
            reason=_p2_hrv_reason,
        ),
        "P2-SLEEP": RuleSpec(
            rule_id="P2-SLEEP", priority="P2", title="睡眠得分或时长偏低 → 强度减量",
            basis=Basis.DEVICE,
            basis_note="Garmin 睡眠得分低于 60 或睡眠时长 < 6.0h，阈值为候选值。",
            indicators=("sleep_score", "sleep_hours"),
            trigger=f"sleep_score < {cfg.SLEEP_SCORE_LOW} 或 sleep_hours < {cfg.SLEEP_HOURS_LOW}",
            exceptions="缺失不判定", action="降级：强度减量，可生成但不上传",
            ai_authority=AIAuthority.NONE, version=v,
            thresholds={"sleep_low": cfg.SLEEP_SCORE_LOW, "sleep_hours_low": cfg.SLEEP_HOURS_LOW},
            hard_block_upload=True, adjust_intensity=True,
            condition=_p2_sleep, reason=_p2_sleep_reason,
        ),
        "P2-RHR": RuleSpec(
            rule_id="P2-RHR",
            priority="P2",
            title="静息心率升高 → 强度减量",
            basis=Basis.SPORT_SCIENCE,
            basis_note="静息心率高于近 28 天均值 3bpm 以上，是恢复不足的经典信号。",
            indicators=("rhr_today", "rhr_baseline"),
            trigger=f"rhr_today ≥ rhr_baseline + {cfg.RHR_ELEVATED_BPM}",
            exceptions="RHR 或基线缺失不判定",
            action="降级：强度减量，可生成但不上传",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "elevated_bpm": cfg.RHR_ELEVATED_BPM,
                "window_days": cfg.BASELINE_WINDOW_DAYS,
            },
            hard_block_upload=True,
            adjust_intensity=True,
            condition=_p2_rhr,
            reason=_p2_rhr_reason,
        ),
        "P2-READINESS": RuleSpec(
            rule_id="P2-READINESS",
            priority="P2",
            title="综合准备度偏低（45–64）",
            basis=Basis.INFERRED,
            basis_note="候选值：可用恢复维度 >= 2 项且 Readiness 落于 [45, 65) 时触发 P2 减量。",
            indicators=("sleep_score", "hrv_status", "rhr_today", "body_battery_morning"),
            trigger=(
                f"dims >= {cfg.READINESS_MIN_DIMS} 且 "
                f"{cfg.READINESS_REST_THRESHOLD} <= readiness "
                f"< {cfg.READINESS_DOWNGRADE_THRESHOLD}"
            ),
            exceptions="可用维度 < 2 不判定",
            action="降级：切换低冲再生与避炎泡沫轴",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "rest_threshold": cfg.READINESS_REST_THRESHOLD,
                "downgrade_threshold": cfg.READINESS_DOWNGRADE_THRESHOLD,
                "min_dims": cfg.READINESS_MIN_DIMS,
            },
            hard_block_upload=True,
            adjust_intensity=True,
            condition=_p2_readiness,
            reason=_p2_readiness_reason,
        ),
        "P3-PROGRESS": RuleSpec(
            rule_id="P3-PROGRESS",
            priority="P3",
            title="状态良好 → 进阶加量",
            basis=Basis.SPORT_SCIENCE,
            basis_note=(
                "多项恢复指标与 Readiness >=80 同时满足且无饮酒/夜班次日才可加量，"
                "各阈值为候选值。"
            ),
            indicators=(
                "acwr_ratio",
                "hrv_status",
                "sleep_score",
                "body_battery_morning",
                "rhr_today",
            ),
            trigger=(
                f"{cfg.ACWR_PROGRESS_LOW} ≤ acwr_ratio ≤ {cfg.ACWR_PROGRESS_HIGH}"
                f" 且 连续 {cfg.HRV_BALANCED_DAYS_FOR_PROGRESS} 天平衡"
                f" 且 sleep_score ≥ {cfg.SLEEP_SCORE_GOOD}"
                f" 且 battery ≥ {cfg.BATTERY_GOOD}"
                f" 且 readiness ≥ {cfg.READINESS_UPGRADE_THRESHOLD}"
            ),
            exceptions="B 态或有饮酒/夜班次日 → 加量通道关闭",
            action="进阶：时长/距离 +5~10%，力量 +2.5~5% 或 +1~2 reps",
            ai_authority=AIAuthority.NONE,
            version=v,
            thresholds={
                "acwr_low": cfg.ACWR_PROGRESS_LOW,
                "acwr_high": cfg.ACWR_PROGRESS_HIGH,
                "balanced_days": cfg.HRV_BALANCED_DAYS_FOR_PROGRESS,
                "sleep_good": cfg.SLEEP_SCORE_GOOD,
                "sleep_hours_good": cfg.SLEEP_HOURS_GOOD,
                "battery_good": cfg.BATTERY_GOOD,
                "rhr_tolerance_bpm": cfg.RHR_FLAT_TOLERANCE_BPM,
                "readiness_upgrade": cfg.READINESS_UPGRADE_THRESHOLD,
            },
            condition=_p3_progress,
            reason=_p3_progress_reason,
            params={
                "progress_duration_pct": cfg.PROGRESS_DURATION_PCT,
                "progress_strength_pct": cfg.PROGRESS_STRENGTH_PCT,
                "progress_strength_reps": cfg.PROGRESS_STRENGTH_REPS,
            },
        ),
        "P4": RuleSpec(
            rule_id="P4", priority="P4", title="维持原计划", basis=Basis.BUSINESS,
            basis_note="兜底规则：无休息/降级/进阶命中时维持原计划。",
            indicators=(), trigger="以上规则均未命中", exceptions="—",
            action="维持：照原计划执行", ai_authority=AIAuthority.NONE,
            version=v, thresholds={},
        ),
    }
