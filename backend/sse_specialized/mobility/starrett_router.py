"""S4.1 Starrett 5 步评估漏斗、18 种疼痛/24 动作故障路由与 Beighton 高活动度屏蔽。"""

from __future__ import annotations

from sse_specialized._catalog_loader import load_catalog
from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.mobility.schemas import (
    MobilityDiagnosisRequest,
    MobilityPrescriptionPlan,
    StretchTimingContext,
    StretchType,
)


def run_starrett_5step_funnel(req: MobilityDiagnosisRequest) -> MobilityPrescriptionPlan:
    """严格串行 Starrett 五步评估漏斗（步步拦截：红线痛 -> 动作控制 -> 原型/区域 -> 高活动度）。"""
    # Step 0: 神经症状/锐性前夹挤硬红线（GR-03）
    if req.nerve_or_pinch_red_flag:
        raise GuardrailViolationError(
            "GR-03",
            "检测到麻木/刺痛/放射痛/关节前侧锐性夹挤信号，严禁强行牵引或压揉（GR-03）！",
            safe_fallback={"action": "STOP_MOBILITY_IMMEDIATELY", "medical_referral": True},
        )

    is_hyper = req.is_hypermobile or (req.beighton_score is not None and req.beighton_score >= 5)
    debt_min = round((req.sedentary_minutes_today / 30.0) * 4.0, 1)
    warnings: list[str] = []
    if debt_min > 0:
        warnings.append(
            f"今日久坐 {req.sedentary_minutes_today} 分钟："
            f"前链活动度偿还建议 >= {debt_min:g} 分钟。"
        )

    # 急性期 < 72h 或显式 acute_injury 拦截（GR-02）
    is_acute = req.timing_context is StretchTimingContext.ACUTE_INJURY or (
        req.hours_since_injury is not None and req.hours_since_injury < 72.0
    )
    if is_acute:
        hrs_txt = (
            f"伤后 {req.hours_since_injury:.0f}h (< 72h)"
            if req.hours_since_injury is not None
            else "急性损伤期 (acute_injury)"
        )
        return MobilityPrescriptionPlan(
            allow_stretching=False,
            stage="acute_<72h",
            funnel_step_reached=0,
            allowed_stretch_types=[],
            forbidden_stretch_types=list(StretchType),
            min_dose_sec_per_side=0,
            requires_test_retest=False,
            retest_instruction=(
                "急性损伤 72 小时内仅执行 R.I.C.E./无痛等长休息，禁止任何拉伸/压揉。"
            ),
            allow_banded_flossing=False,
            sedentary_anterior_debt_min=debt_min,
            warnings=[
                *warnings,
                f"GR-02 急性期拦截：{hrs_txt}，禁拉伸。",
            ],
            guardrail_triggered="GR-02",
        )

    # Step 1: 尚未通过动作控制审计 -> 先做支撑/单关节法则/Test-Retest 动作筛查，不先给深层松解
    if not req.motor_control_checked:
        return MobilityPrescriptionPlan(
            allow_stretching=not is_hyper,
            stage="step1_motor_control_audit",
            funnel_step_reached=1,
            forbidden_stretch_types=(
                [
                    StretchType.STATIC,
                    StretchType.PASSIVE,
                    StretchType.PNF,
                    StretchType.BALLISTIC,
                ]
                if is_hyper
                else [StretchType.BALLISTIC]
            ),
            motor_control_prerequisite=[
                "Bracing Sequence（中立脊柱 20% 腹内压锁定）",
                "One-Joint Rule（脊柱固定后再做肩/髋球窝扭矩外旋）",
                "Screen Retest（无负重空蹲 / 手枪蹲 / 弓箭步动作控制重测）",
            ],
            min_dose_sec_per_side=120,
            requires_test_retest=True,
            retest_instruction="完成动作控制重测通过后，再进入靶向软组织与关节囊松解。",
            allow_banded_flossing=not is_hyper,
            allowed_movement_categories=(
                ["category_1_foundation_12"]
                if is_hyper
                else [
                    "category_1_foundation_12",
                    "category_2_transition_8",
                    "category_3_terminal_6",
                ]
            ),
            sedentary_anterior_debt_min=debt_min,
            warnings=[
                *warnings,
                "Step 1 动作控制优先：先确认 Bracing 与扭矩姿势，而非盲目松解软组织。",
            ],
        )

    # Step 2/3: 检索 14 区域 / 7 原型 / 24 故障 / 18 疼痛处方库
    cat = load_catalog("starrett_14_areas_18_pains")
    archetypes: list[str] = []
    areas: list[int] = []
    drills: list[str] = []

    if req.fault_key and req.fault_key in cat.get("faults", {}):
        f_entry = cat["faults"][req.fault_key]
        archetypes.extend(f_entry.get("archetypes", []))
        areas.extend(int(a) for a in f_entry.get("areas", []))
        drills.extend(f_entry.get("drills", []))

    if req.pain_key:
        for p in cat.get("pains", []):
            if p.get("pain_key") == req.pain_key:
                drills.append(str(p.get("protocol", "")))

    area_map = {int(a["area_id"]): a for a in cat.get("areas", [])}
    for aid in areas:
        if aid in area_map and area_map[aid].get("mobilizations"):
            drills.append(str(area_map[aid]["mobilizations"])[:180])

    # Step 4: 高活动度屏蔽（Beighton >= 5）
    if is_hyper:
        allowed_cats = ["category_1_foundation_12"]
        allow_flossing = False
        allowed_types = [StretchType.ACTIVE, StretchType.ISOMETRIC]
        forbidden_types = [
            StretchType.STATIC,
            StretchType.PASSIVE,
            StretchType.PNF,
            StretchType.BALLISTIC,
        ]
        # 过滤掉高活动度禁止的 Banded Flossing / 弹力带极端末端牵拉
        drills = [d for d in drills if "floss" not in d.lower()]
        warnings.append(
            "Beighton 高活动度屏蔽：禁用 Banded Flossing 末端牵引、禁用 Static/Passive/PNF，"
            "动作限制于 Cat 1 基础动作并强化等长关节稳定性。"
        )
    else:
        allowed_cats = [
            "category_1_foundation_12",
            "category_2_transition_8",
            "category_3_terminal_6",
        ]
        allow_flossing = True
        allowed_types = [t for t in StretchType if t is not StretchType.BALLISTIC]
        forbidden_types = [StretchType.BALLISTIC]

    if req.is_youth_developing:
        allowed_types = [t for t in allowed_types if t is not StretchType.ISOMETRIC]
        if StretchType.ISOMETRIC not in forbidden_types:
            forbidden_types.append(StretchType.ISOMETRIC)
        warnings.append("青少年发育期护栏（GR-YOUTH-ISO）：全局禁止等长拉伸（ISOMETRIC）。")

    return MobilityPrescriptionPlan(
        allow_stretching=True,
        stage="step4_stability_shield" if is_hyper else "step3_targeted_mobilization",
        funnel_step_reached=4 if is_hyper else 3,
        archetypes=list(dict.fromkeys(archetypes)),
        starrett_areas=list(dict.fromkeys(areas)),
        recommended_drills=drills,
        allowed_stretch_types=allowed_types,
        forbidden_stretch_types=forbidden_types,
        min_dose_sec_per_side=120,
        requires_test_retest=True,
        retest_instruction="单侧累计松解 >=120s 后立刻复测原动作原型受限角度与夹挤疼痛变化。",
        allow_banded_flossing=allow_flossing,
        allowed_movement_categories=allowed_cats,
        sedentary_anterior_debt_min=debt_min,
        warnings=warnings,
    )
