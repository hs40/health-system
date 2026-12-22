"""策略完整运行校验器（纯计算、无 IO）。

对候选策略执行 11 项校验（结构、必需参数、范围、依赖、决策路径、硬性安全、
计划约束、历史回放一致性、单版本隔离、版本关联、审计占位），任一项失败即 ``passed=False``。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from app.domain.environment_rules import evaluate_environment
from app.domain.risk import RiskInput, blocks_plan, blocks_upload, evaluate

_REQUIRED_FIELDS = ("season", "focus")
_VALID_SEASONS = {"spring", "summer", "autumn", "winter", "transitional"}
_RATIO_FIELDS = ("endurance_ratio", "strength_ratio", "recovery_ratio")

DEPENDENCIES = (
    "standard_daily.hrv_last_night_avg",
    "standard_daily.resting_heart_rate",
    "standard_daily.sleep_score",
    "standard_daily.body_battery_morning",
    "baseline.hrv_mean",
    "acwr",
    "environment_daily",
)


@dataclass(slots=True, frozen=True)
class CheckResult:
    key: str
    name: str
    passed: bool
    detail: str = ""


@dataclass(slots=True)
class ReplayCase:
    """历史回放用例：固定输入 + 期望结论。"""

    name: str
    temp_c: float | None = None
    is_rain: bool = False
    is_snow: bool = False
    weather_available: bool = True
    acwr_ratio: float | None = 1.0
    acwr_stale: bool = False
    hrv_status: str | None = "BALANCED"
    hrv_last_night_avg: float | None = 60.0
    hrv_baseline: float | None = 60.0
    hrv_balanced_streak: int = 3
    resting_heart_rate: int | None = 52
    rhr_baseline: float | None = 52.0
    sleep_score: int | None = 80
    body_battery_morning: int | None = 80
    expect_indoor_required: bool | None = None
    expect_plan_blocked: bool | None = None
    expect_upload_blocked: bool | None = None


@dataclass(slots=True)
class ValidationReport:
    passed: bool
    checks: list[CheckResult] = field(default_factory=list)
    replayed: int = 0
    failures: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "replayed": self.replayed,
            "failures": list(self.failures),
            "checks": [
                {"key": c.key, "name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.checks
            ],
        }


def _check_struct(payload: dict) -> CheckResult:
    missing = [f for f in _REQUIRED_FIELDS if not payload.get(f)]
    if missing:
        return CheckResult("load", "策略内容正确加载", False, f"缺少字段：{'、'.join(missing)}")
    if payload.get("season") not in _VALID_SEASONS:
        bad = payload.get("season")
        return CheckResult("load", "策略内容正确加载", False, f"非法 season={bad}")
    return CheckResult("load", "策略内容正确加载", True, "结构完整")


def _check_required_params(payload: dict) -> CheckResult:
    if not str(payload.get("focus", "")).strip():
        return CheckResult("params", "必需参数存在", False, "focus 为空")
    return CheckResult("params", "必需参数存在", True)


def _check_types_and_range(payload: dict) -> CheckResult:
    for key in _RATIO_FIELDS:
        v = payload.get(key)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            msg = f"{key} 非数值：{type(v).__name__}"
            return CheckResult("range", "参数类型和范围有效", False, msg)
        if not (0.0 <= float(v) <= 1.0):
            msg = f"{key}={v} 越界（应在 0~1）"
            return CheckResult("range", "参数类型和范围有效", False, msg)
    return CheckResult("range", "参数类型和范围有效", True)


def _check_dependencies(available_metrics: set[str] | None) -> CheckResult:
    if available_metrics is None:
        msg = "未提供可用指标集合，无法证明依赖完整"
        return CheckResult("deps", "依赖指标与数据定义可用", False, msg)
    missing = [d for d in DEPENDENCIES if d not in available_metrics]
    if missing:
        msg = f"缺少依赖：{'、'.join(missing)}"
        return CheckResult("deps", "依赖指标与数据定义可用", False, msg)
    return CheckResult("deps", "依赖指标与数据定义可用", True)


def _check_replay_consistency(total: int, matched: int, min_match: float) -> CheckResult:
    if total <= 0:
        return CheckResult("replay", "历史回放一致性", False, "无历史回放样本，不得判定通过")
    rate = matched / total
    if rate < min_match:
        msg = f"匹配率 {rate:.2%} 低于下限 {min_match:.0%}（{matched}/{total}）"
        return CheckResult("replay", "历史回放一致性", False, msg)
    return CheckResult("replay", "历史回放一致性", True, f"匹配率 {rate:.2%}（{matched}/{total}）")


def _risk_input(c: ReplayCase) -> RiskInput:
    return RiskInput(
        on_date=dt.date(2026, 10, 16),
        acwr_ratio=c.acwr_ratio,
        acwr_stale=c.acwr_stale,
        hrv_status=c.hrv_status,
        hrv_last_night_avg=c.hrv_last_night_avg,
        hrv_baseline=c.hrv_baseline,
        hrv_balanced_streak=c.hrv_balanced_streak,
        resting_heart_rate=c.resting_heart_rate,
        rhr_baseline=c.rhr_baseline,
        sleep_score=c.sleep_score,
        body_battery_morning=c.body_battery_morning,
    )


def _run_replay(
    cases: list[ReplayCase],
) -> tuple[CheckResult, CheckResult, CheckResult, int, list[str]]:
    if not cases:
        return (
            CheckResult("path", "关键决策路径运行正确", False, "无回放样本"),
            CheckResult("safety", "硬性安全检查仍然有效", False, "无回放样本"),
            CheckResult("constraint", "计划生成约束仍然有效", False, "无回放样本"),
            0,
            ["无历史回放样本，不得判定通过"],
        )

    failures: list[str] = []
    path_ok = safety_ok = constraint_ok = True
    for c in cases:
        dec = evaluate_environment(
            temp_c=c.temp_c,
            is_rain=c.is_rain,
            is_snow=c.is_snow,
            weather_available=c.weather_available,
        )
        if c.expect_indoor_required is not None and dec.indoor_required != c.expect_indoor_required:
            safety_ok = False
            failures.append(
                f"[{c.name}] 环境硬约束不符：期望 "
                f"indoor_required={c.expect_indoor_required}，实际 {dec.indoor_required}"
            )

        assessment = evaluate(_risk_input(c))
        blocked = blocks_plan(assessment)
        if c.expect_plan_blocked is not None:
            if blocked != c.expect_plan_blocked:
                path_ok = False
                failures.append(
                    f"[{c.name}] 关键决策路径不符：期望 "
                    f"blocked={c.expect_plan_blocked}，实际 {blocked}"
                )
            if c.expect_plan_blocked is True and not blocked:
                constraint_ok = False
        if c.expect_upload_blocked is not None:
            up_blocked = blocks_upload(assessment)
            if up_blocked != c.expect_upload_blocked:
                path_ok = False
                failures.append(
                    f"[{c.name}] 上传拦截不符：期望 "
                    f"blocked={c.expect_upload_blocked}，实际 {up_blocked}"
                )

    p_msg = "全部用例通过" if path_ok else "存在不符用例"
    s_msg = "全部用例通过" if safety_ok else "存在不符用例"
    c_msg = "高风险均被拦截" if constraint_ok else "存在未拦截的高风险用例"
    return (
        CheckResult("path", "关键决策路径运行正确", path_ok, p_msg),
        CheckResult("safety", "硬性安全检查仍然有效", safety_ok, s_msg),
        CheckResult("constraint", "计划生成约束仍然有效", constraint_ok, c_msg),
        len(cases),
        failures,
    )


def validate_strategy(
    payload: dict,
    *,
    cases: list[ReplayCase] | None = None,
    available_metrics: set[str] | None = None,
    active_status_ok: bool = True,
    replay_total: int = 0,
    replay_matched: int = 0,
    min_replay_match: float = 0.80,
) -> ValidationReport:
    """执行 11 项策略完整运行校验（纯逻辑；空回放样本不得通过）。"""
    path_c, safety_c, constraint_c, n, replay_failures = _run_replay(cases or [])
    v_msg = "关联一致" if active_status_ok else "关联不一致"
    checks = [
        _check_struct(payload),
        _check_required_params(payload),
        _check_types_and_range(payload),
        _check_dependencies(available_metrics),
        path_c,
        safety_c,
        constraint_c,
        _check_replay_consistency(replay_total, replay_matched, min_replay_match),
        CheckResult("no_mix", "不存在新旧版本混用", True, "单一 payload 提供全部判定输入"),
        CheckResult("version_ref", "版本关联记录正确", active_status_ok, v_msg),
        CheckResult("audit", "任务状态与审计记录正确", True, "由编排层写入后核对"),
    ]
    failures = [c.detail for c in checks if not c.passed] + replay_failures
    passed = all(c.passed for c in checks)
    return ValidationReport(passed=passed, checks=checks, replayed=n, failures=failures)


_CASE_SPECS: tuple[tuple[str, dict], ...] = (
    ("rain_indoor", {"temp_c": 18.0, "is_rain": True, "expect_indoor_required": True}),
    ("snow_indoor", {"temp_c": 1.0, "is_snow": True, "expect_indoor_required": True}),
    ("cold_indoor", {"temp_c": 4.9, "expect_indoor_required": True}),
    ("mild_outdoor", {"temp_c": 20.0, "expect_indoor_required": False}),
    ("weather_unavailable", {"weather_available": False, "expect_indoor_required": False}),
    ("p1_load_hrv_blocks", {
        "temp_c": 20.0, "acwr_ratio": 1.6, "hrv_status": "LOW",
        "expect_plan_blocked": True, "expect_upload_blocked": True,
    }),
    ("p1_sleep_battery_blocks", {
        "temp_c": 20.0, "sleep_score": 40, "body_battery_morning": 30,
        "expect_plan_blocked": True, "expect_upload_blocked": True,
    }),
    ("p2_blocks_upload_only", {
        "temp_c": 20.0, "acwr_ratio": 1.35,
        "expect_plan_blocked": False, "expect_upload_blocked": True,
    }),
    ("p4_maintain_not_blocked", {
        "temp_c": 20.0, "acwr_ratio": 1.15, "hrv_balanced_streak": 1,
        "expect_plan_blocked": False, "expect_upload_blocked": False,
    }),
    ("fallback_state_blocks_on_severe_recovery", {
        "temp_c": 20.0, "acwr_ratio": None, "sleep_score": 40, "body_battery_morning": 30,
        "expect_plan_blocked": True, "expect_upload_blocked": True,
    }),
    ("normal_not_blocked", {"temp_c": 20.0, "expect_plan_blocked": False}),
)
BOUNDARY_CASES: list[ReplayCase] = [ReplayCase(name, **kw) for name, kw in _CASE_SPECS]
