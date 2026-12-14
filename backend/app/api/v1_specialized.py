"""专项运动训练引擎 HTTP API（/api/v1/specialized/*，9 个标准端点）。

宿主约束：
- 单用户男性：由 ``sse_bridge`` 固定注入 ``sex="male"``，无女性/经期字段。
- 零 P0 透出 & 无主观落库：仅消费客观生理/训练指标，绝不透出 P0 医疗裁决。
- 自动叠加 ``PersonalPolicyOverlay``（如居家无有氧器械 -> ``home_no_equipment`` 适配器）。
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.db.models import AthleteProfileRow
from app.db.session import get_session
from app.errors import AppError
from app.schemas.enums import ErrorCode
from app.services.sse_bridge import PersonalPolicyOverlay, evaluate_day_for_host
from sse._catalog_loader import load_catalog as load_core_catalog
from sse_specialized._catalog_loader import load_catalog as load_spec_catalog
from sse_specialized.contracts import (
    CORE_ENGINE_COMPAT,
    SPECIALIZED_SPEC_VERSION,
    SpecializedContext,
)
from sse_specialized.hiit import (
    HIITPrescriptionRequest,
    HIITSessionPrescription,
    calc_mas_map,
    prescribe_hiit_session,
)
from sse_specialized.mobility import (
    MobilityDiagnosisRequest,
    MobilityPrescriptionPlan,
    route_mobility_diagnosis,
)
from sse_specialized.running import (
    RunningMacroPlan,
    RunningPlanRequest,
    VdotCalcRequest,
    VdotPaceProfile,
    compute_vdot_profile,
    generate_running_macro_plan,
)
from sse_specialized.strength import (
    BarbellNLPDirective,
    BarbellNLPStateInput,
    BodyweightDirective,
    BodyweightProgressionInput,
    SPSTBiomechReport,
    SPSTBiomechRequest,
    YayogDirective,
    YayogPlanRequest,
    advance_nlp_state,
    evaluate_bodyweight_step,
    evaluate_spst_vbt,
    generate_yayog_week,
)

logger = logging.getLogger("hs.api.v1_specialized")

router = APIRouter(prefix="/v1/specialized", tags=["specialized"])

SPECIALIZED_HEADERS = {
    "X-Specialized-Engine-Version": SPECIALIZED_SPEC_VERSION,
    "X-Core-Engine-Compat": CORE_ENGINE_COMPAT,
}

_CATALOG_MAP: dict[str, tuple[str, str]] = {
    "core": ("core", "core_exercises_80"),
    "vdot": ("spec", "vdot_tables"),
    "treadmill": ("spec", "treadmill_grade_table_7_1"),
    "strength": ("spec", "strength_exercises_unified"),
    "yayog": ("spec", "yayog_133_exercises"),
    "walker_stretches": ("spec", "walker_135_stretches"),
    "walker_injuries_sports": ("spec", "walker_37_injuries_sports"),
    "starrett": ("spec", "starrett_14_areas_18_pains"),
}


def _attach_headers(response: Response) -> None:
    for k, v in SPECIALIZED_HEADERS.items():
        response.headers[k] = v


def _load_policy(session: Session) -> PersonalPolicyOverlay:
    row = session.exec(select(AthleteProfileRow)).first()
    return PersonalPolicyOverlay.from_json(row.personal_policy_json if row is not None else None)


def _build_host_context(
    session: Session,
    settings: Settings,
    *,
    as_of_date: dt.date | None = None,
) -> tuple[SpecializedContext, PersonalPolicyOverlay]:
    day = as_of_date or dt.date.today()
    policy = _load_policy(session)
    try:
        decision = evaluate_day_for_host(session, day, settings)
        # P0 绝对不透出至宿主专项上下文；仅传递 P1-P4 客观负荷缩放与室内外决策
        notes = tuple(
            r for r in decision.arbitration.arbitration_notes if "P0" not in r.upper()
        )
        ctx = SpecializedContext(
            as_of_date=day,
            volume_multiplier=float(decision.arbitration.volume_multiplier),
            pace_power_multiplier=float(decision.arbitration.pace_power_multiplier),
            intensity_cap=decision.arbitration.intensity_cap,
            force_indoor_cardio=bool(decision.force_indoor),
            allow_stretching=True,
            blocked_modalities=("STRENGTH",) if decision.strength_forbidden else (),
            arbitration_notes=notes,
            metadata={
                "sex": "male",
                "enable_p0": False,
                "host_priority": decision.host_priority.value,
                "context_degraded": False,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "专项接口构建宿主上下文异常，启用 Fail-Safe 保守降级 (0.75x): %s", exc
        )
        ctx = SpecializedContext(
            as_of_date=day,
            volume_multiplier=0.75,
            pace_power_multiplier=1.0,
            intensity_cap="<= Z2",
            allow_stretching=True,
            blocked_modalities=("HIIT", "PROGRESS"),
            arbitration_notes=("宿主生理上下文异常，已降级为保守 0.75x 负荷并禁用 HIIT/进阶",),
            metadata={"sex": "male", "enable_p0": False, "context_degraded": True},
        )
    return ctx, policy


@router.post("/running/vdot-paces", response_model=VdotPaceProfile)
def post_vdot_paces(req: VdotCalcRequest, response: Response) -> VdotPaceProfile:
    """S1：VDOT 查表双向插值、6 秒配速校验与 Table 9.1 停训复出核算。"""
    _attach_headers(response)
    return compute_vdot_profile(req)


@router.post("/running/plan-generate", response_model=RunningMacroPlan)
def post_running_plan_generate(
    req: RunningPlanRequest,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> RunningMacroPlan:
    """S1：Daniels / Hansons / Pfitzinger 跑步流派自动路由与周期生成（R-01~R-17）。"""
    _attach_headers(response)
    ctx, _ = _build_host_context(session, settings)
    return generate_running_macro_plan(req, ctx=ctx)


@router.post("/strength/spst-vbt-eval", response_model=SPSTBiomechReport)
def post_strength_spst_vbt_eval(
    req: SPSTBiomechRequest, response: Response
) -> SPSTBiomechReport:
    """S2.1：SPST ESD/Hill 爆发力曲线、VBT 停组判据与 L3 腰椎载荷审计。"""
    _attach_headers(response)
    return evaluate_spst_vbt(req)


@router.post("/strength/barbell-nlp", response_model=BarbellNLPDirective)
def post_strength_barbell_nlp(
    req: BarbellNLPStateInput, response: Response
) -> BarbellNLPDirective:
    """S2.2：Starting Strength 3e 热身阶梯、微调递增与 18 项技术诊断（BP_01/PC_02 拦截）。"""
    _attach_headers(response)
    return advance_nlp_state(req)


@router.post("/strength/bodyweight-step", response_model=BodyweightDirective)
def post_strength_bodyweight_step(
    req: BodyweightProgressionInput, response: Response
) -> BodyweightDirective:
    """S2.3：《囚徒健身》CC1/CC2 PARC 晋级门控、爆发力三/六原则与单侧 60s 校验。"""
    _attach_headers(response)
    return evaluate_bodyweight_step(req)


@router.post("/strength/yayog-plan", response_model=YayogDirective)
def post_strength_yayog_plan(req: YayogPlanRequest, response: Response) -> YayogDirective:
    """S2.5：《无器械健身》YAYOG 四级评定、2.0 版阶梯时长与 10 周 LP/DUP 处方。"""
    _attach_headers(response)
    return generate_yayog_week(req)


@router.post("/hiit/profile-and-prescribe", response_model=HIITSessionPrescription)
def post_hiit_profile_and_prescribe(
    req: HIITPrescriptionRequest,
    response: Response,
    session: Session = Depends(get_session),
) -> HIITSessionPrescription:
    """S3：HIIT 生理画像（MAS/IFT）+ CR-06 + 个人居家无器械策略适配处方。"""
    _attach_headers(response)
    policy = _load_policy(session)
    eff_profile = req.profile
    if eff_profile.mas_mps is None and (
        eff_profile.six_min_run_distance_m is not None
        or eff_profile.ift_30_15_v_kmh is not None
    ):
        calc = calc_mas_map(
            eff_profile.six_min_run_distance_m,
            ift_30_15_v_kmh=eff_profile.ift_30_15_v_kmh,
        )
        eff_profile = eff_profile.model_copy(update={"mas_mps": calc["mas_mps"]})
    eff_req = req.model_copy(
        update={
            "profile": eff_profile,
            "home_no_cardio_machines": (
                req.home_no_cardio_machines or policy.home_no_cardio_machines
            ),
        }
    )
    return prescribe_hiit_session(eff_req)


@router.post("/mobility/diagnose-and-prescribe", response_model=MobilityPrescriptionPlan)
def post_mobility_diagnose_and_prescribe(
    req: MobilityDiagnosisRequest, response: Response
) -> MobilityPrescriptionPlan:
    """S4：Starrett 5 步评估漏斗 + Walker 9 类拉伸 + 37 伤病/运动客观路由（无主观落库）。"""
    _attach_headers(response)
    return route_mobility_diagnosis(req)


@router.get("/catalogs/{domain}")
def get_specialized_catalog(
    domain: str,
    response: Response,
    q: str | None = Query(None, description="可选关键字过滤"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """只读查询 6 大运动科学静态词库元数据与分页条目。"""
    _attach_headers(response)
    spec = _CATALOG_MAP.get(domain)
    if spec is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"未知专项词库域：{domain}（可选：{', '.join(sorted(_CATALOG_MAP))}）",
        )
    source_kind, cat_name = spec
    data = (
        load_core_catalog(cat_name)
        if source_kind == "core"
        else load_spec_catalog(cat_name)
    )
    out: dict[str, Any] = {
        "domain": domain,
        "version": data.get("version"),
        "sha256": data.get("sha256"),
    }
    list_key = next(
        (k for k in ("exercises", "nodes", "stretches", "injuries", "areas", "rows") if k in data),
        None,
    )
    if list_key and isinstance(data[list_key], list):
        items = data[list_key]
        if q:
            ql = q.strip().lower()
            items = [it for it in items if ql in str(it).lower()]
        out["total"] = len(items)
        out["items"] = items[offset : offset + limit]
    else:
        out["payload"] = data
    return out
