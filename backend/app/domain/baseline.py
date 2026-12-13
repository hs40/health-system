"""个人基线引擎（纯计算、无 IO）：统一 28 天滚动窗口 ``(as_of - 28, as_of]``，委托 sse.baseline。"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

from app.domain.rule_registry import (
    BASELINE_MIN_SAMPLES,
    BASELINE_SIGMA_MULTIPLIER,
    BASELINE_WINDOW_DAYS,
)
from app.schemas.domain import Baseline, StandardDaily
from sse import baseline as sse_baseline

BASELINE_VERSION = 3
DEFAULT_WINDOW_DAYS = BASELINE_WINDOW_DAYS
FULL_HISTORY_WINDOW_DAYS = 0  # 历史兼容哨兵：0 表示截至 as_of 的全部历史
MIN_SAMPLES = BASELINE_MIN_SAMPLES

SUPPORTED_METRICS: dict[str, str] = {
    "hrv_last_night_avg": "hrv_last_night_avg",
    "resting_heart_rate": "resting_heart_rate",
    "sleep_duration_sec": "sleep_duration_sec",
    "ln_rmssd": "ln_rmssd",
    "ln_rmssd_rr_ratio": "ln_rmssd_rr_ratio",
}


@dataclass(frozen=True, slots=True)
class MetricPolicy:
    window_days: int
    threshold: str  # "p10" | "p90" | "meanPlusSigma" | "meanMinusSigma"

    @property
    def full_history(self) -> bool:
        return self.window_days == FULL_HISTORY_WINDOW_DAYS


_THRESHOLD_KINDS: dict[str, str] = {
    "hrv_last_night_avg": "meanMinusSigma",
    "resting_heart_rate": "meanPlusSigma",
    "sleep_duration_sec": "meanMinusSigma",
    "ln_rmssd": "meanMinusSigma",
    "ln_rmssd_rr_ratio": "meanMinusSigma",
}
METRIC_POLICIES: dict[str, MetricPolicy] = {
    metric: MetricPolicy(window_days=DEFAULT_WINDOW_DAYS, threshold=kind)
    for metric, kind in _THRESHOLD_KINDS.items()
}


def policy_for(metric: str) -> MetricPolicy:
    if metric not in METRIC_POLICIES:
        raise ValueError(f"不支持的基线指标：{metric}")
    return METRIC_POLICIES[metric]


def compute(
    metric: str,
    values: list[float],
    *,
    window_days: int | None = None,
    version: int = BASELINE_VERSION,
    now: dt.datetime | None = None,
) -> Baseline | None:
    """由一组数值计算基线（含 SWC 0.2/0.5 与 CV%）；无有效样本返回 ``None``。"""
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return None
    wd = policy_for(metric).window_days if window_days is None else window_days
    st = sse_baseline.compute_rolling_baseline(metric, clean, min_samples=MIN_SAMPLES)
    if st is None:
        return None
    return Baseline(
        metric=metric,
        version=version,
        window_days=wd,
        mean=st.mean,
        std=st.std,
        p10=st.p10,
        p90=st.p90,
        mature=st.mature,
        swc_02=st.swc_02,
        swc_05=st.swc_05,
        cv_pct=st.cv_pct,
        computed_at=now or dt.datetime.now(),
    )


def _extract_metric_value(d: StandardDaily, metric: str) -> float | None:
    if metric == "ln_rmssd":
        return (
            math.log(float(d.hrv_last_night_avg))
            if d.hrv_last_night_avg is not None and d.hrv_last_night_avg > 0
            else None
        )
    if metric == "ln_rmssd_rr_ratio":
        return sse_baseline.compute_ln_rmssd_rr_ratio(d.hrv_last_night_avg, d.resting_heart_rate)
    attr = SUPPORTED_METRICS[metric]
    v = getattr(d, attr)
    return float(v) if v is not None else None


def window_values(
    dailies: list[StandardDaily],
    metric: str,
    as_of: dt.date,
    window_days: int | None = None,
) -> list[float]:
    """取窗口内有效值（升序，严格无前视：``start < d.date <= as_of``）。"""
    if metric not in SUPPORTED_METRICS:
        raise ValueError(f"不支持的基线指标：{metric}")
    wd = policy_for(metric).window_days if window_days is None else window_days
    start = None if wd == FULL_HISTORY_WINDOW_DAYS else as_of - dt.timedelta(days=wd)
    out: list[float] = []
    for d in sorted(dailies, key=lambda x: x.date):
        if d.date > as_of:
            break
        if start is not None and not (start < d.date):
            continue
        if (val := _extract_metric_value(d, metric)) is not None:
            out.append(val)
    return out


def from_dailies(
    dailies: list[StandardDaily],
    metric: str,
    as_of: dt.date,
    *,
    window_days: int | None = None,
    version: int = BASELINE_VERSION,
    now: dt.datetime | None = None,
) -> Baseline | None:
    values = window_values(dailies, metric, as_of, window_days)
    return compute(metric, values, window_days=window_days, version=version, now=now)


def compute_all(
    dailies: list[StandardDaily],
    as_of: dt.date,
    *,
    window_days: int | None = None,
    version: int = BASELINE_VERSION,
    now: dt.datetime | None = None,
) -> dict[str, Baseline]:
    out: dict[str, Baseline] = {}
    for metric in SUPPORTED_METRICS:
        b = from_dailies(dailies, metric, as_of, window_days=window_days, version=version, now=now)
        if b is not None:
            out[metric] = b
    return out


def threshold_low(metric: str, b: Baseline) -> float | None:
    kind = policy_for(metric).threshold
    if kind == "p10":
        return b.p10
    return (b.mean - BASELINE_SIGMA_MULTIPLIER * b.std) if kind == "meanMinusSigma" else None


def threshold_high(metric: str, b: Baseline) -> float | None:
    kind = policy_for(metric).threshold
    if kind == "p90":
        return b.p90
    return (b.mean + BASELINE_SIGMA_MULTIPLIER * b.std) if kind == "meanPlusSigma" else None


def with_thresholds(metric: str, b: Baseline) -> Baseline:
    return b.model_copy(
        update={
            "threshold_low": threshold_low(metric, b),
            "threshold_high": threshold_high(metric, b),
        }
    )
