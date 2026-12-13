"""四级优先级规则族规范定义（纯函数、无 IO）。"""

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


def _hrv_effective_delta(inp: Any, th: dict) -> tuple[float, bool]:
    std = getattr(inp, "hrv_baseline_std", None)
    if getattr(inp, "hrv_baseline_mature", True) and std is not None:
        return max(float(std), float(th.get("std_floor_ms", 3.0))) * float(
            th.get("sigma_multiplier", 1.0)
        ), True
    return float(th.get("delta_ms", 5.0)), False


def _lt(attr: str, key: str) -> Callable[[Any, DataState, dict], bool]:
    return lambda i, _, t: (v := getattr(i, attr, None)) is not None and v < t[key]


def _ge(attr: str, key: str) -> Callable[[Any, DataState, dict], bool]:
    return lambda i, _, t: (v := getattr(i, attr, None)) is not None and v >= t[key]


def _tpl(fmt: str) -> Callable[[Any, dict], str]:
    return lambda i, t: fmt.format(i=i, t=t)


def _p1_load_hrv(i: Any, _s: DataState, t: dict) -> bool:
    return (
        i.acwr_ratio is not None and i.acwr_ratio > t["acwr_high"]
        and hrv_unbalanced(i.hrv_status)
    )


def _p1_sleep_bat(i: Any, _s: DataState, t: dict) -> bool:
    return (
        i.sleep_score is not None and i.body_battery_morning is not None
        and i.sleep_score < t["sleep_critical"] and i.body_battery_morning < t["battery_critical"]
    )


def _p1_rhr_critical(i: Any, _s: DataState, t: dict) -> bool:
    if i.rhr_today is None or i.rhr_baseline is None or not getattr(i, "rhr_baseline_mature", True):
        return False
    delta = i.rhr_today - i.rhr_baseline
    hrv_low = getattr(i, "hrv_low_upper", None)
    return delta >= t["rhr_single_delta"] or (
        delta >= t["rhr_critical_delta"] and i.hrv_last_night_avg is not None
        and hrv_low is not None and i.hrv_last_night_avg < hrv_low
    )


def _p1_monotony_streak(i: Any, _s: DataState, t: dict) -> bool:
    mono = getattr(i, "monotony_7d", None)
    if mono is None:
        return False
    streak = int(getattr(i, "training_streak_days", 0) or 0)
    return (mono >= t["monotony_rest"] and streak >= t["streak_guard_days"]) or (
        mono >= t["monotony_high"] and streak >= t["streak_high_days"]
    )


def _p2_hrv(i: Any, _s: DataState, t: dict) -> bool:
    delta, _ = _hrv_effective_delta(i, t)
    hrv, low = i.hrv_last_night_avg, getattr(i, "hrv_low_upper", None)
    return (
        (hrv is not None and i.hrv_baseline is not None and hrv < i.hrv_baseline - delta)
        or (hrv is not None and low is not None and hrv < low)
        or str(i.hrv_status or "").upper() in ("LOW", "UNBALANCED")
    )


def _p2_hrv_reason(i: Any, t: dict) -> str:
    if i.hrv_last_night_avg is not None and i.hrv_baseline is not None:
        delta, used_sd = _hrv_effective_delta(i, t)
        if used_sd:
            mult = float(t.get("sigma_multiplier", 1.0))
            return (
                f"HRV 低于个人基线（{i.hrv_last_night_avg:.1f} < "
                f"{i.hrv_baseline:.1f} - {mult:.1f}σ({delta:.1f}ms)）：强度减量"
            )
        return (
            f"HRV 低于基线（{i.hrv_last_night_avg:.1f} < "
            f"{i.hrv_baseline:.1f} - {delta:.1f}）：强度减量"
        )
    return f"HRV 未平衡（{i.hrv_status}）：强度减量"


def _p2_sleep(i: Any, _s: DataState, t: dict) -> bool:
    sh = getattr(i, "sleep_hours", None)
    return (i.sleep_score is not None and i.sleep_score < t["sleep_low"]) or (
        sh is not None and sh < t["sleep_hours_low"]
    )


def _p2_sleep_reason(i: Any, t: dict) -> str:
    if i.sleep_score is not None and i.sleep_score < t["sleep_low"]:
        return f"睡眠得分偏低（{i.sleep_score} < {t['sleep_low']}）：强度减量"
    return f"睡眠时长偏短（{i.sleep_hours:.1f}h < {t['sleep_hours_low']}h）：强度减量"


def _p2_rhr(i: Any, _s: DataState, t: dict) -> bool:
    return (
        i.rhr_today is not None and i.rhr_baseline is not None
        and getattr(i, "rhr_baseline_mature", True)
        and i.rhr_today >= i.rhr_baseline + t["elevated_bpm"]
    )


def _p3_progress(i: Any, state: DataState, t: dict) -> bool:
    if (
        state is not DataState.FULL or getattr(i, "alcohol_prev", False)
        or getattr(i, "is_night_shift_yesterday", False)
    ):
        return False
    if (sh := getattr(i, "sleep_hours", None)) is not None and sh < t["sleep_hours_good"]:
        return False
    score, _, _ = compute_readiness_score(i)
    return (
        (score is None or score >= t["readiness_upgrade"])
        and i.acwr_ratio is not None and t["acwr_low"] <= i.acwr_ratio <= t["acwr_high"]
        and i.hrv_balanced_streak >= t["balanced_days"]
        and i.sleep_score is not None and i.sleep_score >= t["sleep_good"]
        and i.body_battery_morning is not None and i.body_battery_morning >= t["battery_good"]
        and i.rhr_today is not None and i.rhr_baseline is not None
        and i.rhr_today <= i.rhr_baseline + t["rhr_tolerance_bpm"]
    )


def _rd_range(i: Any, t: dict, lo_k: str | None, hi_k: str) -> bool:
    score, _, dims = compute_readiness_score(i)
    return (
        score is not None and dims >= t["min_dims"]
        and (lo_k is None or score >= t[lo_k]) and score < t[hi_k]
    )


def build_rules_dict(cfg: Any) -> dict[str, RuleSpec]:
    """根据 ``rule_registry`` 常量构造完整 ``RULES`` 注册表。"""
    c, v = cfg, cfg.RULE_VERSION
    _a_rest = "休息：输出 P1 零负荷副交感恢复模板"
    _a_vol, _a_int = "降级：容量减半，可生成但不上传", "降级：强度减量，可生成但不上传"

    def _mk(
        rid: str, prio: str, title: str, note: str, inds: tuple[str, ...], trig: str, th: dict,
        cond: Callable[[Any, DataState, dict], bool] | None = None,
        reason: str | Callable[[Any, dict], str] | None = None,
        *, basis: Basis = Basis.SPORT_SCIENCE, exc: str = "缺失不判定",
        act: str | None = None, vol: bool = False, inten: bool = False,
        params: dict | None = None,
    ) -> tuple[str, RuleSpec]:
        return rid, RuleSpec(
            rule_id=rid, priority=prio, title=title, basis=basis, basis_note=note,
            indicators=inds, trigger=trig, exceptions=exc,
            action=act or (_a_vol if vol else _a_int if inten else _a_rest),
            ai_authority=AIAuthority.NONE, version=v, thresholds=th,
            hard_block_generate=(prio == "P1"), hard_block_upload=(prio in ("P1", "P2")),
            adjust_volume=vol, adjust_intensity=inten, condition=cond,
            reason=_tpl(reason) if isinstance(reason, str) else reason, params=params or {},
        )

    rd_inds = ("sleep_score", "hrv_status", "rhr_today", "body_battery_morning")
    return dict((
        _mk("P1-LOAD-HRV", "P1", "负荷过高 + HRV 不平衡",
            "ACWR 超过 1.5 表示急性负荷相对慢性负荷显著偏高，"
            "叠加 HRV 非平衡态说明恢复不足。阈值为用户给定候选值。",
            ("acwr_ratio", "hrv_status"),
            f"acwr_ratio > {c.ACWR_HIGH} 且 hrv_status != {c.HRV_BALANCED_STATUS}",
            {"acwr_high": c.ACWR_HIGH, "balanced_status": c.HRV_BALANCED_STATUS}, _p1_load_hrv,
            "负荷过高（ACWR {i.acwr_ratio:.2f} > {t[acwr_high]}）"
            "且 HRV 未处于平衡态（{i.hrv_status}）",
            exc="acwr_ratio 缺失 → 不判定；沿用值（acwr_stale）仍可触发",
            act="休息：不生成常规计划、不上传，输出 15–20min 轻度恢复日模板"),
        _mk("P1-SLEEP-BATTERY", "P1", "睡眠极差 + 晨起电量极低",
            "睡眠得分与晨起身体电量同时处于低位，表示夜间恢复严重不足。阈值为用户给定候选值。",
            ("sleep_score", "body_battery_morning"),
            f"sleep_score < {c.SLEEP_SCORE_CRITICAL} 且 "
            f"body_battery_morning < {c.BATTERY_CRITICAL}",
            {"sleep_critical": c.SLEEP_SCORE_CRITICAL, "battery_critical": c.BATTERY_CRITICAL},
            _p1_sleep_bat,
            "睡眠得分极低（{i.sleep_score} < {t[sleep_critical]}）"
            "且晨起电量极低（{i.body_battery_morning} < {t[battery_critical]}）",
            exc="任一项缺失 → 交由单维度规则判定", act="休息：输出 15–20min 零负荷副交感恢复模板"),
        _mk("P1-SLEEP-CRITICAL", "P1", "睡眠评分极低（<50）",
            "统一蓝图 §9.1：sleep_score < 50 单项极差即进入 P1 休息保护。",
            ("sleep_score",), f"sleep_score < {c.SLEEP_SCORE_CRITICAL}",
            {"sleep_critical": c.SLEEP_SCORE_CRITICAL}, _lt("sleep_score", "sleep_critical"),
            "睡眠评分极低（{i.sleep_score} < {t[sleep_critical]}）：强制休息", basis=Basis.DEVICE),
        _mk("P1-BATTERY-CRITICAL", "P1", "晨起身体电量过低（<35）",
            "统一蓝图 §9.1：body_battery_morning < 35 单项过低即进入 P1 休息保护。",
            ("body_battery_morning",), f"body_battery_morning < {c.BATTERY_REST_SINGLE}",
            {"battery_single": c.BATTERY_REST_SINGLE},
            _lt("body_battery_morning", "battery_single"),
            "晨起身体电量过低（{i.body_battery_morning} < {t[battery_single]}）：强制休息",
            basis=Basis.DEVICE),
        _mk("P1-SLEEP-HOURS", "P1", "睡眠时长严重不足（<5.0h）",
            "依据 [Rountree, 第2章] 底线阈值：夜间有效睡眠 <5.0h 认知与代谢修复失衡。",
            ("sleep_hours",), f"sleep_hours < {c.SLEEP_HOURS_CRITICAL}",
            {"sleep_hours_critical": c.SLEEP_HOURS_CRITICAL},
            _lt("sleep_hours", "sleep_hours_critical"),
            "睡眠时长严重不足（{i.sleep_hours:.1f}h < {t[sleep_hours_critical]}h）：强制休息"),
        _mk("P1-RHR-CRITICAL", "P1", "静息心率剧烈升高",
            "依据 [Rountree]：RHR 升高 >=5 bpm 且 HRV 跌破低区，或 RHR 飙升 >=10 bpm。",
            ("rhr_today", "rhr_baseline", "hrv_last_night_avg"),
            f"rhr_delta >= {c.RHR_CRITICAL_DELTA_BPM}+HRV低 或 >= {c.RHR_REST_SINGLE_DELTA_BPM}",
            {"rhr_critical_delta": c.RHR_CRITICAL_DELTA_BPM,
             "rhr_single_delta": c.RHR_REST_SINGLE_DELTA_BPM}, _p1_rhr_critical,
            lambda i, _: (f"静息心率显著飙升（+{i.rhr_today - i.rhr_baseline:.1f} bpm）："
                          "副交感恢复严重受阻，强制休息"), exc="RHR 或基线缺失不判定"),
        _mk("P1-PAIN", "P1", "痛症或全身发热红线",
            "依据 [Rountree] 颈部以下症状及局部关节/韧带锐痛红线。",
            ("pain_warning_flag",), "pain_warning_flag == True", {},
            lambda i, _, __: bool(getattr(i, "pain_warning_flag", False)),
            "痛症/发热红线预警触发：停止常规训练，进入零负荷恢复模板",
            exc="默认 False", act="休息：禁止训练，立即休整排查"),
        _mk("P1-READINESS", "P1", "综合准备度评分过低（<45）",
            "候选值：仅在可用恢复维度 >= 2 项且 Readiness < 45 时闭环触发 P1。",
            rd_inds, f"dims >= {c.READINESS_MIN_DIMS} 且 readiness < {c.READINESS_REST_THRESHOLD}",
            {"rest_threshold": c.READINESS_REST_THRESHOLD, "min_dims": c.READINESS_MIN_DIMS},
            lambda i, _, t: _rd_range(i, t, None, "rest_threshold"),
            lambda i, t: (f"综合准备度评分过低（{compute_readiness_score(i)[0]} < "
                          f"{t['rest_threshold']}）：强制休息"),
            basis=Basis.INFERRED, exc="可用维度 < 2 不判定", act="休息：输出 P1 零负荷恢复模板"),
        _mk("P1-MONOTONY-STREAK", "P1", "连续训练 + 周负荷单一性过高插休",
            "高单一性叠加连续训练易致交感亢奋与失眠，强制主动插休恢复。",
            ("monotony_7d", "training_streak_days"),
            f"(monotony_7d >= {c.MONOTONY_REST_THRESHOLD} 且 streak >= {c.STREAK_REST_GUARD_DAYS}) "
            f"或 (monotony_7d >= {c.MONOTONY_HIGH_THRESHOLD} 且 streak >= 2)",
            {"monotony_rest": c.MONOTONY_REST_THRESHOLD,
             "streak_guard_days": c.STREAK_REST_GUARD_DAYS,
             "monotony_high": c.MONOTONY_HIGH_THRESHOLD, "streak_high_days": 2},
            _p1_monotony_streak,
            lambda i, _: (
                f"连续训练 {int(getattr(i, 'training_streak_days', 0) or 0)} 天且周负荷单一性过高"
                f"（Monotony={i.monotony_7d:.2f}）：主动插休恢复，防止交感亢奋失眠"
            ), exc="monotony_7d 缺失或连续训练天数不足不判定",
            act="休息：主动插休，输出 P1 恢复模板"),
        _mk("P2-LOAD", "P2", "负荷偏高 → 容量减半",
            "ACWR 进入 1.3–1.5 区间：总量偏高，降低容量以抑制负荷继续累积。",
            ("acwr_ratio",), f"{c.ACWR_ELEVATED} ≤ acwr_ratio ≤ {c.ACWR_HIGH}",
            {"acwr_elevated": c.ACWR_ELEVATED, "acwr_high": c.ACWR_HIGH},
            _ge("acwr_ratio", "acwr_elevated"),
            "负荷偏高（ACWR {i.acwr_ratio:.2f} ≥ {t[acwr_elevated]}）：容量减半",
            exc="acwr_ratio 缺失不判定", vol=True),
        _mk("P2-TSB", "P2", "累计疲劳较深（TSB < -20）",
            "双因素模型体能-疲劳差低于 -20.0，主动减载防止非功能性过度疲劳。",
            ("tsb",), f"tsb < {c.TSB_FATIGUE_THRESHOLD}",
            {"tsb_threshold": c.TSB_FATIGUE_THRESHOLD}, _lt("tsb", "tsb_threshold"),
            "累计疲劳较深（TSB {i.tsb:.1f} < {t[tsb_threshold]}）：容量减半", vol=True),
        _mk("P2-MONOTONY", "P2", "周负荷单一性过高（Monotony >= 2.0）",
            "Foster 7 日负荷单一性达到或超过 2.0，提示缺乏高低波浪调节与恢复日，需主动减荷。",
            ("monotony_7d",), f"monotony_7d >= {c.MONOTONY_HIGH_THRESHOLD}",
            {"monotony_threshold": c.MONOTONY_HIGH_THRESHOLD},
            _ge("monotony_7d", "monotony_threshold"),
            "周负荷单一性过高（Monotony {i.monotony_7d:.2f} ≥ "
            "{t[monotony_threshold]:.1f}）：主动减荷插入恢复", vol=True),
        _mk("P2-HRV", "P2", "HRV 显著低于基线 → 强度减量",
            "HRV 低于近 28 天基线 1.0 倍个人标准差（未成熟时回退 5ms）、跌破个人下限或非平衡状态。",
            ("hrv_last_night_avg", "hrv_baseline", "hrv_baseline_std", "hrv_status"),
            f"hrv_last_night_avg < hrv_baseline - {c.HRV_LOW_SIGMA_MULTIPLIER:.1f}σ 或 非平衡",
            {"delta_ms": c.HRV_LOW_DELTA_MS, "sigma_multiplier": c.HRV_LOW_SIGMA_MULTIPLIER,
             "std_floor_ms": c.HRV_STD_FLOOR_MS, "window_days": c.BASELINE_WINDOW_DAYS},
            _p2_hrv, _p2_hrv_reason, exc="全缺失不判定", inten=True),
        _mk("P2-SLEEP", "P2", "睡眠得分或时长偏低 → 强度减量",
            "Garmin 睡眠得分低于 60 或睡眠时长 < 6.0h，阈值为候选值。",
            ("sleep_score", "sleep_hours"),
            f"sleep_score < {c.SLEEP_SCORE_LOW} 或 sleep_hours < {c.SLEEP_HOURS_LOW}",
            {"sleep_low": c.SLEEP_SCORE_LOW, "sleep_hours_low": c.SLEEP_HOURS_LOW},
            _p2_sleep, _p2_sleep_reason, basis=Basis.DEVICE, inten=True),
        _mk("P2-RHR", "P2", "静息心率升高 → 强度减量",
            "静息心率高于近 28 天均值 3bpm 以上，是恢复不足的经典信号。",
            ("rhr_today", "rhr_baseline"), f"rhr_today ≥ rhr_baseline + {c.RHR_ELEVATED_BPM}",
            {"elevated_bpm": c.RHR_ELEVATED_BPM, "window_days": c.BASELINE_WINDOW_DAYS}, _p2_rhr,
            "静息心率升高（{i.rhr_today} ≥ {i.rhr_baseline:.1f} + {t[elevated_bpm]}）：强度减量",
            exc="RHR 或基线缺失不判定", inten=True),
        _mk("P2-READINESS", "P2", "综合准备度偏低（45–64）",
            "候选值：可用恢复维度 >= 2 项且 Readiness 落于 [45, 65) 时触发 P2 减量。",
            rd_inds,
            f"dims >= {c.READINESS_MIN_DIMS} 且 "
            f"{c.READINESS_REST_THRESHOLD} <= readiness < {c.READINESS_DOWNGRADE_THRESHOLD}",
            {"rest_threshold": c.READINESS_REST_THRESHOLD,
             "downgrade_threshold": c.READINESS_DOWNGRADE_THRESHOLD,
             "min_dims": c.READINESS_MIN_DIMS},
            lambda i, _, t: _rd_range(i, t, "rest_threshold", "downgrade_threshold"),
            lambda i, t: (f"综合准备度偏低（{compute_readiness_score(i)[0]} < "
                          f"{t['downgrade_threshold']}）：减量再生"),
            basis=Basis.INFERRED, exc="可用维度 < 2 不判定",
            act="降级：切换低冲再生与避炎泡沫轴", inten=True),
        _mk("P3-PROGRESS", "P3", "状态良好 → 进阶加量",
            "多项恢复指标与 Readiness >=80 同时满足且无饮酒/夜班次日才可加量，各阈值为候选值。",
            ("acwr_ratio", "hrv_status", "sleep_score", "body_battery_morning", "rhr_today"),
            f"{c.ACWR_PROGRESS_LOW} ≤ acwr_ratio ≤ {c.ACWR_PROGRESS_HIGH}"
            f" 且 连续 {c.HRV_BALANCED_DAYS_FOR_PROGRESS} 天平衡"
            f" 且 sleep_score ≥ {c.SLEEP_SCORE_GOOD} 且 battery ≥ {c.BATTERY_GOOD}"
            f" 且 readiness ≥ {c.READINESS_UPGRADE_THRESHOLD}",
            {"acwr_low": c.ACWR_PROGRESS_LOW, "acwr_high": c.ACWR_PROGRESS_HIGH,
             "balanced_days": c.HRV_BALANCED_DAYS_FOR_PROGRESS, "sleep_good": c.SLEEP_SCORE_GOOD,
             "sleep_hours_good": c.SLEEP_HOURS_GOOD, "battery_good": c.BATTERY_GOOD,
             "rhr_tolerance_bpm": c.RHR_FLAT_TOLERANCE_BPM,
             "readiness_upgrade": c.READINESS_UPGRADE_THRESHOLD},
            _p3_progress,
            "负荷适宜（ACWR {i.acwr_ratio:.2f}，{t[acwr_low]}~{t[acwr_high]}）+ "
            "HRV 连续 {i.hrv_balanced_streak} 天平衡 + 睡眠 {i.sleep_score} + "
            "电量 {i.body_battery_morning} + RHR {i.rhr_today} 不高于基线：可加量",
            exc="B 态或有饮酒/夜班次日 → 加量通道关闭",
            act="进阶：时长/距离 +5~10%，力量 +2.5~5% 或 +1~2 reps",
            params={"progress_duration_pct": c.PROGRESS_DURATION_PCT,
                    "progress_strength_pct": c.PROGRESS_STRENGTH_PCT,
                    "progress_strength_reps": c.PROGRESS_STRENGTH_REPS}),
        _mk("P4", "P4", "维持原计划", "兜底规则：无休息/降级/进阶命中时维持原计划。",
            (), "以上规则均未命中", {}, basis=Basis.BUSINESS, exc="—", act="维持：照原计划执行"),
    ))
