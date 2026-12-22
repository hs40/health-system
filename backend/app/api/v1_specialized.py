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
from app.db.models import TrainingSessionRow
from app.db.session import get_session
from app.domain.dates import local_today
from app.errors import AppError
from app.schemas.enums import ErrorCode, PriorityLevel, Sport
from app.services.daily_plan_gate import week_day_context
from app.services.sse_bridge import PersonalPolicyOverlay, evaluate_day_for_host
from app.storage.config_store import get_latest_athlete_profile
from sse._catalog_loader import load_catalog as load_core_catalog
from sse.schemas import SportModality
from sse_specialized._catalog_loader import load_catalog as load_spec_catalog
from sse_specialized.contracts import (
    CORE_ENGINE_COMPAT,
    SPECIALIZED_SPEC_VERSION,
    CoreArbitrationGateError,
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
    "X-Engine-Version": CORE_ENGINE_COMPAT,
}

_CATALOG_MAP: dict[str, tuple[str, str]] = {
    "core": ("core", "core_exercises_80"),
    "vdot": ("spec", "vdot_tables"),
    "running_vdot": ("spec", "vdot_tables"),
    "treadmill": ("spec", "treadmill_grade_table_7_1"),
    "strength": ("spec", "strength_exercises_unified"),
    "strength_300": ("spec", "strength_exercises_unified"),
    "yayog": ("spec", "yayog_133_exercises"),
    "walker_stretches": ("spec", "walker_135_stretches"),
    "stretches_135": ("spec", "walker_135_stretches"),
    "walker_injuries_sports": ("spec", "walker_37_injuries_sports"),
    "injuries_37": ("spec", "walker_37_injuries_sports"),
    "starrett": ("spec", "starrett_14_areas_18_pains"),
    "areas_14": ("spec", "starrett_14_areas_18_pains"),
}


def _attach_headers(response: Response, *, data_tier: str | None = None) -> None:
    for k, v in SPECIALIZED_HEADERS.items():
        response.headers[k] = v
    if data_tier:
        response.headers["X-Data-Tier"] = data_tier


def _load_policy(session: Session) -> PersonalPolicyOverlay:
    row = get_latest_athlete_profile(session)
    return PersonalPolicyOverlay.from_json(row.personal_policy_json if row is not None else None)


def _build_host_context(
    session: Session,
    settings: Settings,
    *,
    as_of_date: dt.date | None = None,
    planned_modality: SportModality = SportModality.RUNNING,
) -> tuple[SpecializedContext, PersonalPolicyOverlay]:
    day = as_of_date or local_today(settings)
    policy = _load_policy(session)
    try:
        _, night_today, night_yest, _ = week_day_context(session, day)
        decision = evaluate_day_for_host(
            session,
            day,
            settings,
            is_night_shift_today=night_today,
            is_night_shift_yesterday=night_yest,
            planned_modality=planned_modality,
        )
        # P0 绝对不透出至宿主专项上下文；仅传递 P1-P4 客观负荷缩放与室内外决策
        notes = tuple(
            r for r in decision.arbitration.arbitration_notes if "P0" not in r.upper()
        )
        blocked_mods = tuple(
            dict.fromkeys(
                [
                    *decision.arbitration.blocked_modalities,
                    *(("STRENGTH",) if decision.strength_forbidden else ()),
                ]
            )
        )
        is_rest = decision.host_priority is PriorityLevel.REST
        ctx = SpecializedContext(
            as_of_date=day,
            volume_multiplier=0.0 if is_rest else float(decision.arbitration.volume_multiplier),
            pace_power_multiplier=(
                0.0 if is_rest else float(decision.arbitration.pace_power_multiplier)
            ),
            intensity_cap="REST" if is_rest else decision.arbitration.intensity_cap,
            force_indoor_cardio=bool(decision.force_indoor),
            allow_stretching=bool(decision.arbitration.allow_stretching),
            blocked_modalities=blocked_mods,
            arbitration_notes=notes,
            metadata={
                "sex": "male",
                "enable_p0": False,
                "host_priority": decision.host_priority.value,
                "sse_priority": decision.arbitration.highest_priority,
                "data_tier": decision.readiness.data_tier.value,
                "strength_forbidden": bool(decision.strength_forbidden),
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


def _enforce_core_gate(ctx: SpecializedContext, *, modality: str) -> None:
    if modality == "MOBILITY":
        if not ctx.allow_stretching:
            raise CoreArbitrationGateError(
                "核心仲裁当前禁止拉伸与关节松解（allow_stretching=False）。"
            )
        return
    if ctx.is_p1_rest():
        raise CoreArbitrationGateError(
            f"核心仲裁触发 P1/REST 熔断，禁止下发 {modality} 高强专项处方。"
        )
    if modality == "STRENGTH" and "STRENGTH" in ctx.blocked_modalities:
        raise CoreArbitrationGateError(
            "核心仲裁/夜班次日护栏禁止力量训练（strength_forbidden=True）。"
        )
    if modality == "HIIT" and "HIIT" in ctx.blocked_modalities:
        raise CoreArbitrationGateError("核心仲裁或降级保护当前禁止 HIIT 处方。")


def _has_strength_within_24h(session: Session, day: dt.date) -> bool:
    for d in (day, day + dt.timedelta(days=1)):
        planned, _, _, _ = week_day_context(session, d)
        if planned is not None and planned.sport is Sport.STRENGTH:
            return True
    rows = session.exec(
        select(TrainingSessionRow).where(
            TrainingSessionRow.date >= day,
            TrainingSessionRow.date <= day + dt.timedelta(days=1),
            TrainingSessionRow.sport == Sport.STRENGTH.value,
        )
    ).all()
    return any(r.status != "superseded" for r in rows)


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
    """S1：Daniels / Hansons / Pfitzinger 跑步流派自动路由与周期生成（R-01~R-17）。

    刻意约定（与 test_specialized_api.py 对齐）：P1/REST 熔断时不返回 409 Conflict，
    而是通过 ``ctx`` 传入核心裁决，输出 HTTP 200 全周清零 ``0.0 km`` + 7 天全 ``OFF`` 课表。
    """
    ctx, _ = _build_host_context(session, settings)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    return generate_running_macro_plan(req, ctx=ctx)


@router.post("/strength/spst-vbt-eval", response_model=SPSTBiomechReport)
def post_strength_spst_vbt_eval(
    req: SPSTBiomechRequest,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> SPSTBiomechReport:
    """S2.1：SPST ESD/Hill 爆发力曲线、VBT 停组判据与 L3 腰椎载荷审计。"""
    ctx, _ = _build_host_context(session, settings, planned_modality=SportModality.STRENGTH)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="STRENGTH")
    return evaluate_spst_vbt(req)


@router.post("/strength/barbell-nlp", response_model=BarbellNLPDirective)
def post_strength_barbell_nlp(
    req: BarbellNLPStateInput,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> BarbellNLPDirective:
    """S2.2：Starting Strength 3e 热身阶梯、微调递增与 18 项技术诊断（BP_01/PC_02 拦截）。"""
    ctx, _ = _build_host_context(session, settings, planned_modality=SportModality.STRENGTH)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="STRENGTH")
    return advance_nlp_state(req)


@router.post("/strength/bodyweight-step", response_model=BodyweightDirective)
def post_strength_bodyweight_step(
    req: BodyweightProgressionInput,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> BodyweightDirective:
    """S2.3：《囚徒健身》CC1/CC2 PARC 晋级门控、爆发力三/六原则与单侧 60s 校验。"""
    ctx, _ = _build_host_context(session, settings, planned_modality=SportModality.STRENGTH)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="STRENGTH")
    return evaluate_bodyweight_step(req)


@router.post("/strength/yayog-plan", response_model=YayogDirective)
def post_strength_yayog_plan(
    req: YayogPlanRequest,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> YayogDirective:
    """S2.5：《无器械健身》YAYOG 四级评定、2.0 版阶梯时长与 10 周 LP/DUP 处方。"""
    ctx, _ = _build_host_context(session, settings, planned_modality=SportModality.STRENGTH)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="STRENGTH")
    return generate_yayog_week(req)


@router.post("/hiit/profile-and-prescribe", response_model=HIITSessionPrescription)
def post_hiit_profile_and_prescribe(
    req: HIITPrescriptionRequest,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HIITSessionPrescription:
    """S3：HIIT 生理画像（MAS/IFT）+ CR-06 + 个人居家无器械策略适配处方。"""
    ctx, policy = _build_host_context(session, settings, planned_modality=SportModality.HIIT)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="HIIT")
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
    eff_home_no_eq = (
        policy.home_no_cardio_machines
        if req.home_no_cardio_machines is None
        else bool(req.home_no_cardio_machines)
    )
    eff_modality = req.modality
    if ctx.force_indoor_cardio and eff_modality == "running":
        eff_modality = "home_no_equipment" if eff_home_no_eq else "treadmill"
    eff_has_str_24h = bool(
        req.has_strength_in_next_24h or _has_strength_within_24h(session, ctx.as_of_date)
    )
    eff_req = req.model_copy(
        update={
            "profile": eff_profile,
            "modality": eff_modality,
            "home_no_cardio_machines": eff_home_no_eq,
            "has_strength_in_next_24h": eff_has_str_24h,
        }
    )
    return prescribe_hiit_session(eff_req)


@router.post("/mobility/diagnose-and-prescribe", response_model=MobilityPrescriptionPlan)
def post_mobility_diagnose_and_prescribe(
    req: MobilityDiagnosisRequest,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> MobilityPrescriptionPlan:
    """S4：Starrett 5 步评估漏斗 + Walker 9 类拉伸 + 37 伤病/运动客观路由（无主观落库）。"""
    ctx, _ = _build_host_context(session, settings, planned_modality=SportModality.MOBILITY)
    _attach_headers(response, data_tier=str(ctx.metadata.get("data_tier") or "T0"))
    _enforce_core_gate(ctx, modality="MOBILITY")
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
    if "injuries" in data and "sports" in data:
        ql = q.strip().lower() if q else None
        inj_items = [
            it for it in data["injuries"] if not ql or ql in str(it).lower()
        ]
        sp_items = [
            it for it in data["sports"] if not ql or ql in str(it).lower()
        ]
        out["total"] = len(inj_items)
        out["totals"] = {"injuries": len(inj_items), "sports": len(sp_items)}
        out["items"] = inj_items[offset : offset + limit]
        out["injuries_total"] = len(inj_items)
        out["injuries"] = inj_items[offset : offset + limit]
        out["sports_total"] = len(sp_items)
        out["sports"] = sp_items[offset : offset + limit]
        return out

    if "areas" in data and "pains" in data and "faults" in data:
        ql = q.strip().lower() if q else None
        areas_items = [it for it in data["areas"] if not ql or ql in str(it).lower()]
        pains_items = [it for it in data["pains"] if not ql or ql in str(it).lower()]
        raw_faults = data["faults"]
        if isinstance(raw_faults, dict):
            faults_list = [
                {"fault_key": k, **(v if isinstance(v, dict) else {"value": v})}
                for k, v in raw_faults.items()
            ]
        else:
            faults_list = list(raw_faults)
        faults_items = [it for it in faults_list if not ql or ql in str(it).lower()]
        out["total"] = len(areas_items)
        out["totals"] = {
            "areas": len(areas_items),
            "pains": len(pains_items),
            "faults": len(faults_items),
        }
        out["items"] = areas_items[offset : offset + limit]
        out["areas_total"] = len(areas_items)
        out["areas"] = areas_items[offset : offset + limit]
        out["pains_total"] = len(pains_items)
        out["pains"] = pains_items[offset : offset + limit]
        out["faults_total"] = len(faults_items)
        out["faults"] = faults_items[offset : offset + limit]
        out["archetypes"] = data.get("archetypes", [])
        out["movement_hierarchy"] = data.get("movement_hierarchy", {})
        return out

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
