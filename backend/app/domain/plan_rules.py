"""周计划确定性安全规则（纯函数、无 IO、不依赖 LLM）。"""

from __future__ import annotations

import datetime as dt
import statistics
from dataclasses import dataclass
from enum import StrEnum

from app.domain.load.hr import ZONE_NAMES
from app.schemas.domain import TrainingSession, WeekPlanDay
from app.schemas.enums import Sport
from sse.periodization import audit_concurrent_plan, check_weekly_volume_spike

VALID_ZONES: frozenset[str] = frozenset(ZONE_NAMES)
_HARD, _MOD = frozenset({"Z4", "Z5"}), frozenset({"Z3", "Z4", "Z5"})
_GOAL_SPORTS: dict[str, Sport] = {
    "cardio": Sport.RUNNING, "fatLossMuscle": Sport.STRENGTH,
    "muscleEndurance": Sport.STRENGTH, "maxStrength": Sport.STRENGTH, "flexibility": Sport.MOBILITY,
}
GOAL_LABELS: dict[str, str] = {
    "cardio": "心肺功能", "fatLoss": "减脂减重", "fatLossMuscle": "减脂增肌",
    "flexibility": "柔韧度", "muscleEndurance": "肌肉耐力", "maxStrength": "最大力量",
}


class ConflictType(StrEnum):
    RECOVERY_GAP = "recovery_gap"
    NIGHT_SHIFT = "night_shift"
    LOAD_SPIKE = "load_spike"
    SPORT_CONFLICT = "sport_conflict"
    GOAL_MISMATCH = "goal_mismatch"
    LONG_RUN_SHARE = "long_run_share"
    POLARIZATION_CAP = "polarization_cap"
    HIEE_FREQ_CAP = "hiee_freq_cap"
    WEEKLY_PROGRESSION_CAP = "weekly_progression_cap"
    CONCURRENCY_INTERFERENCE = "concurrency_interference"


class ConflictSeverity(StrEnum):
    INFO = "info"
    WARN = "warn"
    BLOCK = "block"


_SEV_ORDER = {ConflictSeverity.BLOCK: 0, ConflictSeverity.WARN: 1, ConflictSeverity.INFO: 2}


@dataclass(slots=True)
class PlanConflict:
    """结构化冲突：可直接序列化给前端，按 ``days`` 挂到对应卡片。"""

    days: list[str]
    type: ConflictType
    severity: ConflictSeverity
    hard_block: bool
    message: str
    source: str = "rule"

    def to_dict(self) -> dict:
        return {
            "days": list(self.days), "kind": str(self.type), "severity": str(self.severity),
            "hard_block": self.hard_block, "message": self.message, "source": self.source,
        }


def _mk(days: list[str], ct: ConflictType, sev: ConflictSeverity, msg: str) -> PlanConflict:
    return PlanConflict(
        days=days, type=ct, severity=sev, hard_block=(sev is ConflictSeverity.BLOCK), message=msg
    )


def _zone(s: TrainingSession) -> str | None:
    z = (s.target_hr_zone or "").strip().upper()
    return z if z in VALID_ZONES else None


def _is_mod(s: TrainingSession) -> bool:
    if s.sport is Sport.MOBILITY:
        return False
    z = _zone(s)
    return (s.sport is Sport.STRENGTH) if z is None else (z in _MOD)


def _is_hard(s: TrainingSession) -> bool:
    return s.sport is not Sport.MOBILITY and _zone(s) in _HARD


def _is_hi_run(s: TrainingSession) -> bool:
    return s.sport is Sport.RUNNING and (
        _zone(s) in _MOD or any(isinstance(st, dict) and st.get("repeat") for st in s.main)
    )


def _dur(s: TrainingSession) -> int:
    return int(s.duration_min or 0)


def _wd(d: dt.date) -> str:
    return "周" + "一二三四五六日"[d.weekday()]


def _pair_and_streak_conflicts(ordered: list[WeekPlanDay]) -> list[PlanConflict]:
    """相邻日冲突（连续高强度/高强度跑次日力量/连续力量/连续跑步）+ 连续 ≥3 天中高强度。"""
    CT, CS = ConflictType, ConflictSeverity  # noqa: N806
    out: list[PlanConflict] = []
    for p, c in zip(ordered, ordered[1:], strict=False):
        if not (p.session and c.session):
            continue
        a, b, pair = p.session, c.session, [p.date.isoformat(), c.date.isoformat()]
        if _is_hard(a) and _is_hard(b):
            out.append(_mk(
                pair, CT.RECOVERY_GAP, CS.BLOCK,
                f"{_wd(p.date)}与{_wd(c.date)}连续两天高强度（{a.target_hr_zone}/{b.target_hr_zone}），"
                "两次训练间隔不足 24 小时，恢复不足。建议把其中一天降为 Z2 或改为休息。",
            ))
        if _is_hi_run(a) and b.sport is Sport.STRENGTH:
            out.append(_mk(
                pair, CT.RECOVERY_GAP, CS.BLOCK,
                f"{_wd(p.date)}高强度跑步后，{_wd(c.date)}禁止紧接力量训练"
                "（CR-06 力量前 24h 无冲击白名单 + 防失眠护栏）。"
                "建议改为休息、柔韧拉伸或轻松有氧。",
            ))
        elif a.sport is Sport.STRENGTH and _is_hard(b) and b.sport in (
            Sport.RUNNING, Sport.INDOOR_CARDIO
        ):
            out.append(_mk(
                pair, CT.CONCURRENCY_INTERFERENCE, CS.WARN,
                f"CR-03 同期干扰提示：{_wd(p.date)}力量训练后次日{_wd(c.date)}安排高强耐力课，"
                "请确保两课间隔 ≥ 24 小时（否则易影响糖原与肌力输出，建议改 Z2 或延后）。",
            ))
        elif a.sport is Sport.STRENGTH and b.sport is Sport.STRENGTH:
            out.append(_mk(
                pair, CT.SPORT_CONFLICT, CS.BLOCK,
                f"{_wd(p.date)}与{_wd(c.date)}禁止连续两天安排力量训练"
                "（力量防失眠硬护栏：连续练易引发交感持续兴奋）。"
                "请至少间隔 1 天并建议 19:30 前完成。",
            ))
        elif a.sport is Sport.RUNNING and b.sport is Sport.RUNNING:
            out.append(_mk(
                pair, CT.SPORT_CONFLICT, CS.WARN,
                f"{_wd(p.date)}与{_wd(c.date)}连续安排跑步训练，"
                "同部位/同动作模式恢复不足。建议中间插入不同类型或休息。",
            ))

    run: list[WeekPlanDay] = []
    for d in (*ordered, None):
        if d is not None and d.session is not None and _is_mod(d.session):
            run.append(d)
            continue
        if len(run) >= 3:
            out.append(_mk(
                [run[0].date.isoformat(), run[-1].date.isoformat()], CT.RECOVERY_GAP, CS.BLOCK,
                f"{_wd(run[0].date)}至{_wd(run[-1].date)}连续 {len(run)} 天中高强度训练没有恢复日，"
                "超出周内恢复间隔上限。建议至少插入一天休息或 Z1 恢复跑。",
            ))
        run = []
    return out


def _night_and_spike_conflicts(ordered: list[WeekPlanDay]) -> list[PlanConflict]:
    """夜班次日强度校验 + 单日时长尖峰校验（相对本周其余训练日中位数）。"""
    CT, CS = ConflictType, ConflictSeverity  # noqa: N806
    out: list[PlanConflict] = []
    by_date = {d.date: d for d in ordered}
    for d in ordered:
        nxt = by_date.get(d.date + dt.timedelta(days=1)) if d.is_night_shift else None
        if nxt is None or nxt.session is None:
            continue
        s, pair = nxt.session, [d.date.isoformat(), nxt.date.isoformat()]
        if _is_hard(s):
            out.append(_mk(
                pair, CT.NIGHT_SHIFT, CS.BLOCK,
                f"{_wd(d.date)}夜班，次日{_wd(nxt.date)}安排「{s.name}」（{_zone(s)} 高强度）。"
                "夜班后睡眠与恢复受压缩，高强度训练风险高。建议改为 Z2 以内或休息。",
            ))
        else:
            out.append(_mk(
                pair, CT.NIGHT_SHIFT, CS.INFO,
                f"{_wd(d.date)}夜班，次日{_wd(nxt.date)}训练已控制在中低强度，"
                "请按晨起恢复指标（HRV / 静息心率）临时下调时长。",
            ))

    durs = [dur for d in ordered if d.session and (dur := _dur(d.session)) > 0]
    if len(durs) >= 2:
        for d in ordered:
            if d.session is None or (dur := _dur(d.session)) <= 0:
                continue
            med = statistics.median([x for x in durs if x != dur] or durs)
            if med <= 0:
                continue
            ratio = dur / med
            if ratio >= 2.5 and dur >= 120:
                out.append(_mk(
                    [d.date.isoformat()], CT.LOAD_SPIKE, CS.BLOCK,
                    f"{_wd(d.date)}「{d.session.name}」时长 {dur} 分钟，"
                    f"是本周单日中位数（{med:.0f} 分钟）的 {ratio:.1f} 倍，"
                    "负荷尖峰过大。建议拆分到两天，或缩短至 90 分钟以内。",
                ))
            elif ratio >= 1.8 and dur >= 90:
                out.append(_mk(
                    [d.date.isoformat()], CT.LOAD_SPIKE, CS.WARN,
                    f"{_wd(d.date)}时长 {dur} 分钟，明显高于本周其余训练"
                    f"（中位数 {med:.0f} 分钟），注意次日安排恢复。",
                ))
    return out


def _goal_conflicts(
    days: list[WeekPlanDay], goal_weights: dict[str, float] | None
) -> list[PlanConflict]:
    """五项长期目标周覆盖校验。"""
    weights = goal_weights or {}
    if not weights:
        return []
    sessions = [d.session for d in days if d.session is not None]
    presented = {s.sport for s in sessions}
    has_endur = any(
        s.sport is Sport.STRENGTH
        and any(st.reps >= 12 or st.rest_sec <= 60 for st in (s.strength or []))
        for s in sessions
    )
    total_min = sum(_dur(s) for s in sessions)
    flex_min = sum(
        float(_dur(s)) if s.sport is Sport.MOBILITY
        else sum(float(st.get("duration_sec") or 0) for st in s.cooldown) / 60.0
        for s in sessions
    )
    top = max(weights, key=lambda k: weights[k])
    out: list[PlanConflict] = []
    for goal, sport in _GOAL_SPORTS.items():
        if weights.get(goal, 0) <= 0:
            continue
        covered = (
            (goal == "cardio" and (Sport.RUNNING in presented or Sport.INDOOR_CARDIO in presented))
            or (goal == "muscleEndurance" and has_endur)
            or (goal == "flexibility" and total_min > 0
                and (flex_min / total_min >= 0.15 or flex_min >= 30.0))
            or (goal not in ("muscleEndurance", "flexibility") and sport in presented)
            or (goal not in ("cardio", "maxStrength", "flexibility") and goal != top)
        )
        if not covered:
            out.append(_mk(
                [], ConflictType.GOAL_MISMATCH, ConflictSeverity.INFO,
                f"本周没有安排可推进「{GOAL_LABELS.get(goal, goal)}」的充分训练"
                f"（权重 {weights[goal]:.2f}）。若为阶段性取舍，请在下周计划说明。",
            ))
    return out


def _running_structure_conflicts(
    ordered: list[WeekPlanDay], *, prev_week_run_min: int | None = None
) -> list[PlanConflict]:
    """跑步结构红线：单次长跑 >42% 且 >=55min、Z4+Z5 占比 >22%、周 HIEE >2 次、周增幅 >10%。"""
    CT, CS = ConflictType, ConflictSeverity  # noqa: N806
    run_days = [
        d for d in ordered
        if d.session is not None and d.session.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO)
    ]
    if not run_days:
        return []
    out: list[PlanConflict] = []
    total_min = sum(_dur(d.session) for d in run_days if d.session is not None)
    if len(run_days) >= 3 and total_min > 0:
        longest = max(run_days, key=lambda d: _dur(d.session))  # type: ignore[arg-type]
        l_min = _dur(longest.session)  # type: ignore[arg-type]
        if (share := l_min / total_min) > 0.42 and l_min >= 55:
            out.append(_mk(
                [longest.date.isoformat()], CT.LONG_RUN_SHARE, CS.WARN,
                f"{_wd(longest.date)}长跑占比 {share * 100:.0f}% 偏高，"
                "建议均衡分配各日有氧时长，防范单日突击负荷拉伤。",
            ))

    high_s, total_s, hiee = 0.0, 0.0, []
    for d in run_days:
        assert d.session is not None
        dur_s = float(_dur(d.session) * 60)
        total_s += dur_s
        has_hi = False
        for st in (x for x in d.session.main if isinstance(x, dict)):
            subs = (
                [(int(st.get("repeat") or 1), sub) for sub in st["steps"] if isinstance(sub, dict)]
                if st.get("repeat") and isinstance(st.get("steps"), list) else [(1, st)]
            )
            for rep, item in subs:
                raw_z = item.get("hr_zone")
                z_str = str(raw_z).upper() if raw_z is not None else ""
                z_key = z_str if z_str.startswith("Z") else f"Z{z_str}"
                if (zone_int(z_key) or 0) >= 4:
                    high_s += rep * float(item.get("duration_sec") or 0)
                    has_hi = True
        if _zone(d.session) in _HARD:
            if not has_hi:
                high_s += dur_s
            hiee.append(d.date.isoformat())
        elif has_hi:
            hiee.append(d.date.isoformat())

    if len(hiee) > 2:
        out.append(_mk(
            hiee, CT.HIEE_FREQ_CAP, CS.BLOCK,
            f"本周安排了 {len(hiee)} 次 Z4/Z5 高强度有氧刺激（上限 <=2 次/周），存在过度训练风险。",
        ))
    if total_s > 0 and (high_s / total_s) > 0.22:
        out.append(_mk(
            hiee, CT.POLARIZATION_CAP, CS.WARN,
            f"本周高强度有氧（Z4+Z5）时间占比 {high_s / total_s * 100:.0f}% 偏高，"
            "建议严格守住 80/20 极化分布（低强度 Z1-Z2 >=80%）。",
        ))
    spike_pct, is_cliff = check_weekly_volume_spike(prev_week_run_min, total_min)
    if is_cliff and spike_pct is not None:
        out.append(_mk(
            [], CT.WEEKLY_PROGRESSION_CAP, CS.BLOCK,
            f"本周有氧总时长较上周激增 +{spike_pct:.0f}%（突破 >30% 伤病悬崖硬红线），"
            "已触发强制阻断并需下调本周容量。",
        ))
    elif (
        prev_week_run_min is not None and prev_week_run_min > 0
        and (growth := (total_min - prev_week_run_min) / prev_week_run_min) > 0.10 + 1e-6
    ):
        out.append(_mk(
            [], CT.WEEKLY_PROGRESSION_CAP, CS.WARN,
            f"本周有氧总时长较上周增长 {growth * 100:.0f}%"
            "（超过 10% 渐进上限），建议适度平缓增量。",
        ))
    return out


_PATTERN_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("卧推", "俯卧撑", "推胸"), "horizontal_push"),
    (("划船", "反向划船"), "horizontal_pull"),
    (("推举", "肩推"), "vertical_push"),
    (("引体", "下拉", "死挂"), "vertical_pull"),
    (("深蹲", "箭步", "分腿蹲"), "knee_dominant"),
    (("硬拉", "臀桥", "屈膝", "滑地"), "hip_dominant"),
)


def _concurrency_conflicts(ordered: list[WeekPlanDay]) -> list[PlanConflict]:
    """CR-01~CR-09 同期训练结构干扰审计。"""
    pattern_sets: dict[str, float] = {}
    hi_count = 0
    for d in ordered:
        ts = d.session
        if ts is None:
            continue
        if ts.sport is Sport.RUNNING and _zone(ts) in _MOD:
            hi_count += 1
        if ts.sport is Sport.STRENGTH:
            for st in ts.strength or []:
                for kws, pat in _PATTERN_KEYWORDS:
                    if any(k in st.exercise for k in kws):
                        pattern_sets[pat] = pattern_sets.get(pat, 0.0) + st.sets
                        break

    if not pattern_sets and hi_count == 0:
        return []
    audit = audit_concurrent_plan(
        high_impact_endurance_per_week=hi_count,
        weekly_pattern_sets=pattern_sets,
    )
    out: list[PlanConflict] = []
    for msg in audit.hard_blocks:
        out.append(_mk([], ConflictType.CONCURRENCY_INTERFERENCE, ConflictSeverity.BLOCK, msg))
    for msg in audit.violations:
        if msg.startswith("CR-08") and len(pattern_sets) >= 2:
            out.append(_mk([], ConflictType.CONCURRENCY_INTERFERENCE, ConflictSeverity.WARN, msg))
    return out


def check_plan(
    days: list[WeekPlanDay], *,
    goal_weights: dict[str, float] | None = None, prev_week_run_min: int | None = None,
) -> list[PlanConflict]:
    """对一周计划做确定性安全校验。"""
    if not days:
        return []
    ordered = sorted(days, key=lambda d: d.date)
    out = [
        *_pair_and_streak_conflicts(ordered), *_night_and_spike_conflicts(ordered),
        *_running_structure_conflicts(ordered, prev_week_run_min=prev_week_run_min),
        *_concurrency_conflicts(ordered),
        *_goal_conflicts(days, goal_weights),
    ]
    out.sort(key=lambda c: (_SEV_ORDER[c.severity], c.days))
    return out


def has_hard_block(conflicts: list[PlanConflict]) -> bool:
    return any(c.hard_block for c in conflicts)


def valid_zone(value: object) -> str | None:
    """目标心率区间白名单校验：仅接受 Z1–Z5，其余 → None。"""
    return str(value) if value in VALID_ZONES else None


def zone_int(value: object) -> int | None:
    """``"Z3"`` → ``3``；None/脏值/越界 → None。"""
    s = str(value or "")
    ok = len(s) == 2 and s[0] == "Z" and s[1].isdigit() and 1 <= int(s[1]) <= 5
    return int(s[1:]) if ok else None
