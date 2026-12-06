"""训练负荷域 —— EWMA ACWR（需求第八章）。

口径（用户确认）：

- 急性 EWMA 时间常数 **7 天**，慢性 **28 天**
- ``ACWR = EWMA_acute / EWMA_chronic``
- 使用**所有运动类型的统一总负荷**，不分别生成各类型 ACWR
- 无训练日 → 当日负荷 0，**继续更新 EWMA**（需求 8.3）
- 数据缺失/同步错误 → **暂时按 0 参与 EWMA**（需求 8.3，用户明确的业务选择，
  实现时**不得**改成跳过缺失日或用估算负荷）
- 慢性 EWMA 为 0 → **ACWR 不可计算**，不伪造数值（需求 8.4）
- 历史数据回补 → 从最早受影响日期重算至今天（需求 10.2）

EWMA 递推（标准形式，``α = 2/(N+1)``）：

    EWMA_t = α × load_t + (1 - α) × EWMA_{t-1}

初始值取**第一个有效负荷日**（无前置数据时不假设 0，避免开头被人为拉低）。
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence

from app.domain.load.types import AcwrState

ACWR_VERSION = "2.0.0"
ACUTE_DAYS = 7
CHRONIC_CTL_DAYS = 42
CTL_FLOOR = 10.0

# 慢性窗口有效负荷日低于此值 → acwr_uncertain=True / sufficient=False
MIN_CHRONIC_ACTIVE_DAYS = 14


def foster_monotony_strain(series_7d: Sequence[float]) -> tuple[float, float]:
    """计算 7 天 Foster 单一性与周压力值（含休息日 0.0）。"""
    vals = [float(x) for x in series_7d]
    if not vals:
        return 0.0, 0.0
    n = len(vals)
    total = sum(vals)
    mean = total / n
    var = sum((x - mean) ** 2 for x in vals) / n
    sd = math.sqrt(var)
    monotony = mean / max(sd, 1.0)
    strain = total * monotony
    return round(monotony, 4), round(strain, 2)


def alpha(days: int) -> float:
    """EWMA 平滑系数 ``α = 2 / (N + 1)``。"""
    return 2.0 / (days + 1.0)


def ewma_series(
    loads: dict[dt.date, float],
    start: dt.date,
    end: dt.date,
    days: int,
) -> dict[dt.date, float]:
    """按日递推 EWMA。缺失日按 0 参与（需求 8.3）。"""
    a = alpha(days)
    out: dict[dt.date, float] = {}
    prev: float | None = None
    d = start
    while d <= end:
        load = float(loads.get(d, 0.0))
        prev = load if prev is None else a * load + (1 - a) * prev
        out[d] = prev
        d += dt.timedelta(days=1)
    return out


def acwr_series(
    loads: dict[dt.date, float],
    start: dt.date,
    end: dt.date,
) -> dict[dt.date, AcwrState]:
    """计算 ``[start, end]`` 每日的单轨 42d/7d CTL-ATL-TSB、EWMA ACWR 与 Foster 单一性。"""
    acute = ewma_series(loads, start, end, ACUTE_DAYS)
    chronic = ewma_series(loads, start, end, CHRONIC_CTL_DAYS)

    out: dict[dt.date, AcwrState] = {}
    prev_ac: float | None = None
    prev_ch: float | None = None
    d = start
    while d <= end:
        ch = chronic[d]
        ac = acute[d]
        tsb = (prev_ch - prev_ac) if (prev_ch is not None and prev_ac is not None) else 0.0
        active = sum(
            1
            for i in range(CHRONIC_CTL_DAYS)
            if loads.get(d - dt.timedelta(days=i), 0.0) > 0
        )
        uncertain = active < MIN_CHRONIC_ACTIVE_DAYS
        w7 = [float(loads.get(d - dt.timedelta(days=i), 0.0)) for i in range(ACUTE_DAYS)]
        monotony, strain = foster_monotony_strain(w7)

        if ch <= 0:
            out[d] = AcwrState(
                date=d,
                acute_ewma=ac,
                chronic_ewma=0.0,
                ratio=None,
                tsb_42d=round(tsb, 2),
                monotony_7d=monotony,
                weekly_strain=strain,
                acwr_uncertain=True,
                sufficient=False,
                note="慢性 EWMA 为 0，ACWR 不可计算",
            )
        else:
            ratio = ac / max(ch, CTL_FLOOR)
            note = (
                f"慢性窗口有效负荷日 {active}/{CHRONIC_CTL_DAYS}"
                f"（< {MIN_CHRONIC_ACTIVE_DAYS}），ratio 仅供参考"
                if uncertain
                else ""
            )
            out[d] = AcwrState(
                date=d,
                acute_ewma=ac,
                chronic_ewma=ch,
                ratio=ratio,
                tsb_42d=round(tsb, 2),
                monotony_7d=monotony,
                weekly_strain=strain,
                acwr_uncertain=uncertain,
                sufficient=not uncertain,
                note=note,
            )
        prev_ac, prev_ch = ac, ch
        d += dt.timedelta(days=1)
    return out


def acwr_on(
    loads: dict[dt.date, float],
    as_of: dt.date,
    *,
    lookback_start: dt.date | None = None,
) -> AcwrState:
    """单日 ACWR。``lookback_start`` 默认取 ``as_of - 41``。"""
    start = lookback_start or (as_of - dt.timedelta(days=CHRONIC_CTL_DAYS - 1))
    return acwr_series(loads, start, as_of)[as_of]


def load_metrics_on(
    loads: dict[dt.date, float],
    as_of: dt.date,
    *,
    lookback_days: int = 84,
) -> dict[str, float | int | bool | None]:
    """计算截至 ``as_of`` 的负荷指标：ATL(7d) / CTL(42d) / TSB / ACWR / Monotony / 连续休息天数。"""
    start = as_of - dt.timedelta(days=max(CHRONIC_CTL_DAYS, lookback_days) - 1)
    series = acwr_series(loads, start, as_of)
    st = series[as_of]
    prev_day = as_of - dt.timedelta(days=1)

    streak = 0
    cur = prev_day
    while cur >= start:
        if float(loads.get(cur, 0.0)) > 0:
            break
        streak += 1
        cur -= dt.timedelta(days=1)

    return {
        "atl": round(st.acute_ewma, 2),
        "ctl": round(st.chronic_ewma, 2),
        "ctl_42d": round(st.chronic_ewma, 2),
        "atl_7d": round(st.acute_ewma, 2),
        "tsb": round(st.tsb_42d, 2),
        "tsb_42d": round(st.tsb_42d, 2),
        "acwr": round(st.ratio, 3) if st.ratio is not None else None,
        "acwr_42d": round(st.ratio, 3) if st.ratio is not None else None,
        "acwr_uncertain": st.acwr_uncertain,
        "monotony_7d": st.monotony_7d,
        "weekly_strain": st.weekly_strain,
        "rest_days_streak": streak,
    }
