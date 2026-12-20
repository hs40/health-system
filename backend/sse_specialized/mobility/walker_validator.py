"""S4.2 Walker 9 类拉伸校验矩阵、135 拉伸动作、37 伤病/运动映射与 GR-01~GR-10。"""

from __future__ import annotations

from sse_specialized._catalog_loader import load_catalog
from sse_specialized.mobility.schemas import (
    MobilityDiagnosisRequest,
    MobilityPrescriptionPlan,
    StretchTimingContext,
    StretchType,
    StretchValidationResult,
)
from sse_specialized.mobility.starrett_router import run_starrett_5step_funnel

PRE_WARMUP_FORBIDDEN = {
    StretchType.STATIC,
    StretchType.PASSIVE,
    StretchType.PNF,
    StretchType.ISOMETRIC,
    StretchType.BALLISTIC,
}
SUBACUTE_ALLOWED = {StretchType.STATIC, StretchType.ACTIVE}


def validate_stretch_prescription(
    stretch_type: StretchType,
    context: StretchTimingContext,
    *,
    hours_since_injury: float | None = None,
    ais_hold_sec: float = 1.8,
    is_hypermobile: bool = False,
    is_youth_developing: bool = False,
    nerve_or_pinch_red_flag: bool = False,
) -> StretchValidationResult:
    """Walker 9 类拉伸安全校验矩阵（GR-01~GR-10）。"""
    if nerve_or_pinch_red_flag:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-03",
            reason="存在麻木/刺痛/放射痛/夹挤红线，禁止一切拉伸（GR-03）。",
            safe_alternatives=[],
        )

    if context is StretchTimingContext.ACUTE_INJURY or (
        hours_since_injury is not None and hours_since_injury < 72.0
    ):
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-02",
            reason="急性损伤 < 72 小时禁止一切形式拉伸（GR-02）。",
            safe_alternatives=[],
        )

    if stretch_type is StretchType.BALLISTIC:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-01",
            reason="全局严禁弹振式拉伸（Ballistic Stretching），防止牵张反射撕裂风险（GR-01）。",
            safe_alternatives=[StretchType.DYNAMIC, StretchType.ACTIVE],
        )

    if is_hypermobile and stretch_type in {
        StretchType.STATIC,
        StretchType.PASSIVE,
        StretchType.PNF,
        StretchType.BALLISTIC,
    }:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-HYPER",
            reason="高活动度体质禁止 Static/Passive/PNF/Ballistic 末端牵拉，防止关节囊松弛加重。",
            safe_alternatives=[StretchType.ACTIVE, StretchType.ISOMETRIC],
        )

    if is_youth_developing and stretch_type is StretchType.ISOMETRIC:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-YOUTH-ISO",
            reason="青少年发育期全局禁止等长拉伸（ISOMETRIC），避免骨骺与肌腱过度剪切负荷。",
            safe_alternatives=[StretchType.DYNAMIC, StretchType.ACTIVE],
        )

    if stretch_type is StretchType.AIS and ais_hold_sec > 2.0:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="WALKER-AIS-2S",
            reason=(
                f"AIS 单次保持 {ais_hold_sec:.1f}s > 2.0s，"
                "将诱发牵张反射对抗（WALKER-AIS-2S）。"
            ),
            safe_alternatives=[StretchType.AIS, StretchType.DYNAMIC],
        )

    if context is StretchTimingContext.PRE_WARMUP and stretch_type in PRE_WARMUP_FORBIDDEN:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="WALKER-PRE-STATIC",
            reason=(
                f"训练前热身严禁 {stretch_type}"
                "（导致 4%-10% 神经峰值力量与速率下降，WALKER-PRE-STATIC）。"
            ),
            safe_alternatives=[StretchType.DYNAMIC, StretchType.AIS, StretchType.ACTIVE],
        )

    if (
        context is StretchTimingContext.BETWEEN_MAX_STRENGTH_SETS
        and stretch_type in {StretchType.STATIC, StretchType.PASSIVE, StretchType.PNF}
    ):
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-08",
            reason="最大力量/爆发力组间严禁静态或 PNF 拉伸，以免削弱主动肌募集与刚度（GR-08）。",
            safe_alternatives=[StretchType.DYNAMIC, StretchType.ACTIVE],
        )

    if (
        context is StretchTimingContext.SUBACUTE_INJURY
        or (hours_since_injury is not None and 72.0 <= hours_since_injury < 336.0)
    ) and stretch_type not in SUBACUTE_ALLOWED:
        return StretchValidationResult(
            allowed=False,
            stretch_type=stretch_type,
            context=context,
            guardrail_code="GR-06",
            reason="亚急性恢复期（72h-14d）仅允许轻柔 Static 与 Active 无痛拉伸（GR-06）。",
            safe_alternatives=[StretchType.STATIC, StretchType.ACTIVE],
        )

    return StretchValidationResult(
        allowed=True,
        stretch_type=stretch_type,
        context=context,
        reason="通过 Walker 9 类拉伸时机与安全性校验。",
    )


def route_mobility_diagnosis(req: MobilityDiagnosisRequest) -> MobilityPrescriptionPlan:
    """整合 Starrett 5 步漏斗 + Walker 37 伤病/运动 Top 5 + 135 拉伸与 GR 护栏。"""
    plan = run_starrett_5step_funnel(req)
    stretches_cat = load_catalog("walker_135_stretches")
    stretch_by_id = {s["stretch_id"]: s for s in stretches_cat.get("stretches", [])}
    injury_sport_cat = load_catalog("walker_37_injuries_sports")

    top_ids: list[str] = []
    if req.injury_id:
        for inj in injury_sport_cat.get("injuries", []):
            if inj.get("injury_id") == req.injury_id:
                top_ids.extend(inj.get("walker_top5_stretches", []))
                for aid in inj.get("starrett_mobility_areas", []):
                    if aid not in plan.starrett_areas:
                        plan.starrett_areas.append(int(aid))
                break

    if req.sport_id:
        for sp in injury_sport_cat.get("sports", []):
            if sp.get("sport_id") == req.sport_id:
                for sid in sp.get("walker_top5_stretches", []):
                    if sid not in top_ids:
                        top_ids.append(sid)
                break

    if plan.allow_stretching:
        plan.walker_top5_stretches = [
            stretch_by_id[sid] for sid in top_ids if sid in stretch_by_id
        ]
        # 亚急性期（72h <= h < 336h 或 subacute_injury）：与现有允许集取交集，保留 Beighton 护栏
        if (
            (req.hours_since_injury is not None and 72.0 <= req.hours_since_injury < 336.0)
            or req.timing_context is StretchTimingContext.SUBACUTE_INJURY
        ):
            plan.allowed_stretch_types = [
                t for t in plan.allowed_stretch_types if t in SUBACUTE_ALLOWED
            ]
            for ft in StretchType:
                if ft not in SUBACUTE_ALLOWED and ft not in plan.forbidden_stretch_types:
                    plan.forbidden_stretch_types.append(ft)
            plan.stage = "subacute_72h_to_14d"

        # 训前热身（pre_warmup）：剔除静态/被动/PNF/等长/弹振拉伸（GR-04）
        if req.timing_context is StretchTimingContext.PRE_WARMUP:
            plan.allowed_stretch_types = [
                t for t in plan.allowed_stretch_types if t not in PRE_WARMUP_FORBIDDEN
            ]
            for ft in StretchType:
                if ft in PRE_WARMUP_FORBIDDEN and ft not in plan.forbidden_stretch_types:
                    plan.forbidden_stretch_types.append(ft)

        # 校验当前请求的具体 stretch_type + timing_context
        v_res = validate_stretch_prescription(
            req.requested_stretch_type,
            req.timing_context,
            hours_since_injury=req.hours_since_injury,
            ais_hold_sec=req.ais_hold_sec,
            is_hypermobile=req.is_hypermobile or (
                req.beighton_score is not None and req.beighton_score >= 5
            ),
            is_youth_developing=req.is_youth_developing,
            nerve_or_pinch_red_flag=req.nerve_or_pinch_red_flag,
        )
        if not v_res.allowed:
            plan.warnings.append(v_res.reason)
            plan.guardrail_triggered = v_res.guardrail_code
            if v_res.guardrail_code in (
                "GR-01",
                "WALKER-PRE-STATIC",
                "GR-HYPER",
                "GR-YOUTH-ISO",
                "GR-08",
            ):
                plan.walker_top5_stretches = []
            if v_res.guardrail_code == "WALKER-PRE-STATIC":
                plan.recommended_drills.insert(
                    0,
                    "WALKER-PRE-STATIC 动态激活替代："
                    "改用开合跳、蜘蛛爬、高抬腿或 AIS (<2s) 主动动态热身",
                )

    return plan
