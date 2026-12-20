"""力量训练负荷量化：Volume Load（总吨位）、有效硬组数、8 模式平衡审计与 NSCA 1RM。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from sse.schemas import StrengthSetInput

MOVEMENT_PATTERNS_8: tuple[str, ...] = (
    "horizontal_push",
    "horizontal_pull",
    "vertical_push",
    "vertical_pull",
    "knee_dominant",
    "hip_dominant",
    "core_linear",
    "core_lateral_rotary",
)

ANTAGONIST_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("horizontal_push", "horizontal_pull", "水平推/拉"),
    ("vertical_push", "vertical_pull", "垂直推/拉"),
    ("knee_dominant", "hip_dominant", "膝主导/髋主导"),
    ("core_linear", "core_lateral_rotary", "核心线性/旋转侧屈"),
)

# NSCA 重复次数 → %1RM 官方查表（Spec v3.1.0 §8.2(1)）
NSCA_1RM_TABLE: tuple[tuple[int, float], ...] = (
    (1, 1.00),
    (2, 0.95),
    (3, 0.93),
    (4, 0.90),
    (5, 0.87),
    (6, 0.85),
    (7, 0.83),
    (8, 0.80),
    (9, 0.77),
    (10, 0.75),
    (11, 0.70),
    (12, 0.67),
    (15, 0.65),
)


def nsca_pct_1rm(reps: int) -> float:
    r = max(1, int(reps))
    prev_k, prev_pct = NSCA_1RM_TABLE[0]
    for k, pct in NSCA_1RM_TABLE:
        if r == k:
            return pct
        if r < k:
            ratio = (r - prev_k) / float(k - prev_k)
            return round(prev_pct + ratio * (pct - prev_pct), 4)
        prev_k, prev_pct = k, pct
    return max(0.50, 0.65 - 0.01 * (r - 15))


def nsca_estimate_1rm(load_kg: float, reps: int) -> float:
    """NSCA 查表法估算 1RM（``T-14``：100 kg × 5 reps -> 100/0.87 ≈ 114.94 kg）。"""
    if load_kg <= 0 or reps <= 0:
        return 0.0
    return round(float(load_kg) / nsca_pct_1rm(reps), 2)


def epley_estimate_1rm(load_kg: float, reps: int) -> float:
    """Epley 1RM 估算公式：load * (1 + reps / 30)（Core Spec §8.2）。"""
    if load_kg <= 0 or reps <= 0:
        return 0.0
    if reps == 1:
        return round(float(load_kg), 2)
    return round(float(load_kg) * (1.0 + float(reps) / 30.0), 2)


def brzycki_estimate_1rm(load_kg: float, reps: int) -> float:
    """Brzycki 1RM 估算公式：load * 36 / (37 - reps)（Core Spec §8.2）。"""
    if load_kg <= 0 or reps <= 0:
        return 0.0
    if reps == 1:
        return round(float(load_kg), 2)
    denom = max(1.0, 37.0 - float(reps))
    return round(float(load_kg) * 36.0 / denom, 2)


def apre_6rm_load_adjustment(
    reps_completed: int,
    current_load_kg: float,
) -> tuple[float, float, str]:
    """APRE 6RM 自动调节负荷表（Core Spec §8.2）：返回 (delta_kg, next_load_kg, note)。"""
    r = int(reps_completed)
    if r <= 2:
        delta = -5.0
        note = "APRE 6RM（0-2 次）：下调负荷 -2.5~-5.0 kg"
    elif r <= 4:
        delta = -2.5
        note = "APRE 6RM（3-4 次）：微调负荷 -2.5 kg"
    elif r <= 7:
        delta = 0.0
        note = "APRE 6RM（5-7 次）：维持当前负荷"
    elif r <= 12:
        delta = 2.5
        note = "APRE 6RM（8-12 次）：上调负荷 +2.5~+5.0 kg"
    else:
        delta = 5.0
        note = "APRE 6RM（>=13 次）：上调负荷 +5.0~+7.5 kg"
    next_load = round(max(0.0, float(current_load_kg) + delta), 2)
    return delta, next_load, note


def check_two_for_two_progression(
    recent_logs: Sequence[tuple[int, int]],
    current_load_kg: float,
    *,
    is_lower_or_compound: bool = True,
    step_kg: float = 2.5,
) -> tuple[bool, float, str | None]:
    """NSCA 2-for-2 递增规则：连续 2 次课末组 ``last_set_reps >= target_reps + 2`` 时自动加重。"""
    if len(recent_logs) < 2:
        return False, current_load_kg, None
    last_two = recent_logs[-2:]
    if all(actual >= target + 2 for target, actual in last_two):
        pct = 0.075 if is_lower_or_compound else 0.0375
        raw_inc = max(step_kg, current_load_kg * pct)
        rounded_new = round((current_load_kg + raw_inc) / step_kg) * step_kg
        if rounded_new <= current_load_kg:
            rounded_new = current_load_kg + step_kg
        inc = round(rounded_new - current_load_kg, 2)
        return (
            True,
            round(rounded_new, 2),
            f"触发 2-for-2 规则：连续 2 次末组超目标 +2 reps，负重 +{inc:g} kg",
        )
    return False, current_load_kg, None


@dataclass(frozen=True, slots=True)
class StrengthVolumeSummary:
    volume_load_kg: float
    effective_sets: float
    total_sets: int
    total_reps: int
    pattern_sets: dict[str, float] = field(default_factory=dict)
    proximal_hamstring_sets: float = 0.0
    distal_hamstring_sets: float = 0.0


def compute_volume_load(
    sets: Sequence[StrengthSetInput],
    *,
    body_mass_kg: float | None = None,
    isometric_sec_per_rep: float = 3.0,
) -> StrengthVolumeSummary:
    """计算力量训练总吨位 ``Σ sets × reps × load_kg``（含单侧×2、自重系数与有效硬组）。"""
    total_vl = 0.0
    eff_sets = 0.0
    total_sets = 0
    total_reps = 0
    patterns: dict[str, float] = {p: 0.0 for p in MOVEMENT_PATTERNS_8}
    prox_ham = dist_ham = 0.0
    bw = float(body_mass_kg or 0.0)

    for s in sets:
        reps = int(s.reps)
        if reps <= 0 and s.duration_sec > 0:
            reps = max(1, int(round(s.duration_sec / isometric_sec_per_rep)))
        if s.sets <= 0 or reps <= 0:
            continue
        unit_load = float(s.load_kg)
        if s.is_bodyweight and bw > 0 and s.bodyweight_factor > 0:
            unit_load += bw * float(s.bodyweight_factor)
        mult = 2.0 if s.unilateral else 1.0
        vl = float(s.sets) * float(reps) * unit_load * mult
        total_vl += vl
        total_sets += int(s.sets)
        total_reps += int(s.sets) * reps

        is_hard = (
            (s.ri is not None and s.ri >= 0.60)
            or (s.rir is not None and s.rir <= 4.0)
            or (s.ri is None and s.rir is None and (unit_load > 0 or reps >= 8))
        )
        if is_hard:
            eff_sets += float(s.sets)
            if s.movement_pattern_8 in patterns:
                patterns[s.movement_pattern_8] += float(s.sets)
            if s.hamstring_locus in ("proximal_hip_hinge", "both"):
                prox_ham += float(s.sets)
            if s.hamstring_locus in ("distal_knee_flexion", "both"):
                dist_ham += float(s.sets)

    return StrengthVolumeSummary(
        volume_load_kg=round(total_vl, 2),
        effective_sets=round(eff_sets, 1),
        total_sets=total_sets,
        total_reps=total_reps,
        pattern_sets={k: round(v, 1) for k, v in patterns.items() if v > 0},
        proximal_hamstring_sets=round(prox_ham, 1),
        distal_hamstring_sets=round(dist_ham, 1),
    )


@dataclass(frozen=True, slots=True)
class StructuralBalanceAudit:
    imbalanced_pairs: list[str]
    missing_hamstring_loci: list[str]
    warnings: list[str]


def audit_structural_balance_8(
    pattern_sets: dict[str, float],
    *,
    proximal_hamstring_sets: float = 0.0,
    distal_hamstring_sets: float = 0.0,
    max_ratio: float = 2.0,
    min_pair_sets: float = 0.0,
) -> StructuralBalanceAudit:
    """Contreras 8 大动作模式结构平衡审计（``>2:1`` 失衡检测 + 近/远端腘绳肌双轨校验）。"""
    imbalanced: list[str] = []
    warnings: list[str] = []
    for left, right, label in ANTAGONIST_PAIRS:
        lv = float(pattern_sets.get(left, 0.0) or 0.0)
        rv = float(pattern_sets.get(right, 0.0) or 0.0)
        if lv == 0.0 and rv == 0.0:
            continue
        if (lv + rv) < min_pair_sets:
            continue
        if lv == 0.0 or rv == 0.0:
            if max(lv, rv) >= 2.0:
                imbalanced.append(label)
                warnings.append(
                    f"CR-08 结构失衡（{label}）：{left}={lv:.1f} 组 vs {right}={rv:.1f} 组"
                )
            continue
        ratio = max(lv / rv, rv / lv)
        if ratio > max_ratio:
            imbalanced.append(label)
            warnings.append(
                f"CR-08 结构失衡（{label} 比值 {ratio:.2f}:1 > {max_ratio:.1f}:1）："
                f"{left}={lv:.1f} vs {right}={rv:.1f}"
            )

    missing_ham: list[str] = []
    if proximal_hamstring_sets <= 0 and distal_hamstring_sets > 0:
        missing_ham.append("proximal_hip_hinge")
        warnings.append("CR-08 腘绳肌缺近端伸髋动作（建议补 RDL/臀桥/背伸展）")
    elif distal_hamstring_sets <= 0 and proximal_hamstring_sets > 0:
        missing_ham.append("distal_knee_flexion")
        warnings.append("CR-08 腘绳肌缺远端屈膝动作（建议补北欧/滑动腿弯举）")

    return StructuralBalanceAudit(
        imbalanced_pairs=imbalanced,
        missing_hamstring_loci=missing_ham,
        warnings=warnings,
    )


__all__ = [
    "ANTAGONIST_PAIRS",
    "MOVEMENT_PATTERNS_8",
    "NSCA_1RM_TABLE",
    "StrengthVolumeSummary",
    "StructuralBalanceAudit",
    "audit_structural_balance_8",
    "check_two_for_two_progression",
    "compute_volume_load",
    "nsca_estimate_1rm",
    "nsca_pct_1rm",
]
