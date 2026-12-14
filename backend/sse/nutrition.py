"""确定性运动营养与补水决策树（零 IO / Spec v3.1.0 + 实战方案手册）。

职责：
- 依据训练模态（力量 vs 耐力）、周期目标、时长与出汗量输出客观蛋白/碳水/补水/钠盐范围；
- 强制注入 CR-09（力量/增肌课后禁止冷水浸泡 CWI）与 45min 糖原窗约束；
- 供 ``coach_service`` 与 ``daily_coach_service`` 注入 Prompt（LLM 仅做解释，不可修改确定性范围）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sse.schemas import PrimaryGoal, SportModality


@dataclass(frozen=True, slots=True)
class NutritionInput:
    body_mass_kg: float = 70.0
    modality: SportModality = SportModality.RUNNING
    primary_goal: PrimaryGoal = PrimaryGoal.BODY_COMP_HEALTH
    duration_min: float = 45.0
    intensity_zone: str = "Z2"
    sweat_loss_l: float | None = None
    ambient_temp_c: float | None = None
    is_fat_loss_phase: bool = False


@dataclass(frozen=True, slots=True)
class NutritionPlan:
    protein_g_per_kg_range: tuple[float, float]
    protein_grams_range: tuple[int, int]
    cho_g_per_kg_range: tuple[float, float]
    hydration_ml: int
    sodium_mg_per_l: int
    post_workout_window_note: str
    cwi_guardrail_note: str
    advisories: list[str] = field(default_factory=list)

    def to_prompt_dict(self) -> dict[str, object]:
        return {
            "protein_g_per_kg_range": list(self.protein_g_per_kg_range),
            "protein_grams_range": list(self.protein_grams_range),
            "cho_g_per_kg_range": list(self.cho_g_per_kg_range),
            "hydration_ml": self.hydration_ml,
            "sodium_mg_per_l": self.sodium_mg_per_l,
            "post_workout_window_note": self.post_workout_window_note,
            "cwi_guardrail_note": self.cwi_guardrail_note,
            "advisories": list(self.advisories),
        }


def build_nutrition_plan(inp: NutritionInput) -> NutritionPlan:
    """确定性生成蛋白/碳水/补液与冷疗禁忌建议（纯函数）。"""
    bm = max(40.0, float(inp.body_mass_kg))
    dur = max(0.0, float(inp.duration_min))
    zone = str(inp.intensity_zone or "Z2").upper()
    is_high_int = zone in ("Z3", "Z4", "Z5", "HIIT", "T", "I", "R")

    is_strength = inp.modality is SportModality.STRENGTH or inp.primary_goal in (
        PrimaryGoal.HYPERTROPHY,
        PrimaryGoal.STRENGTH_MAX,
        PrimaryGoal.POWER_EXPLOSIVE,
    )

    prot_rng = (1.7, 2.2) if is_strength else (1.2, 1.7)
    prot_g = (round(bm * prot_rng[0]), round(bm * prot_rng[1]))

    # 碳水按强度/时长分层（含减脂期不饮含糖饮料护栏）
    if dur < 60.0 and not is_high_int and inp.is_fat_loss_phase:
        cho_rng = (3.0, 4.5)
    elif dur >= 90.0 or (dur >= 60.0 and is_high_int):
        cho_rng = (6.0, 8.5)
    else:
        cho_rng = (4.5, 6.5)

    # 出汗补液 150% + 钠 500 mg/L
    if inp.sweat_loss_l is not None and inp.sweat_loss_l > 0:
        sweat_l = float(inp.sweat_loss_l)
    else:
        rate_l_per_h = 0.85 if (inp.ambient_temp_c or 20.0) >= 26.0 else 0.55
        if is_high_int:
            rate_l_per_h *= 1.2
        sweat_l = (dur / 60.0) * rate_l_per_h
    hydration_ml = max(350, int(round(sweat_l * 1.5 * 1000.0)))
    sodium_mg = 500 if (sweat_l >= 0.4 or dur >= 45.0 or (inp.ambient_temp_c or 0) >= 26.0) else 0

    advisories: list[str] = []
    if is_strength:
        post_note = "力量/增肌课后 45–120 min 内摄入 20–30g 优质蛋白 + 适度复合碳水促进合成"
        cwi_note = (
            "CR-09 冷疗禁忌：力量/增肌训练后严禁冷水浸泡（<5 min / CWI 冰浴），以免钝化 mTOR 通路"
        )
        advisories.append(cwi_note)
    elif dur >= 60.0 or is_high_int:
        post_note = (
            "高耗能/间歇训练后 45 min 糖原窗口内补充 1.0–1.2 g/kg 碳水 + 15–20g 优质蛋白"
        )
        cwi_note = "若次日需背靠背赛事恢复，可于练后使用 10–15°C 冷水浸泡 10 min（非力量日）"
    else:
        post_note = "低中强度常规维持日：均衡三餐蛋白与复合碳水即可，无需额外高糖加餐"
        cwi_note = "无冷疗强制需求"

    if dur < 60.0 and not is_high_int and inp.is_fat_loss_phase:
        advisories.append("减脂期中低强度短课：仅补充白水与无糖电解质，严禁额外含糖运动饮料")

    return NutritionPlan(
        protein_g_per_kg_range=prot_rng,
        protein_grams_range=prot_g,
        cho_g_per_kg_range=cho_rng,
        hydration_ml=hydration_ml,
        sodium_mg_per_l=sodium_mg,
        post_workout_window_note=post_note,
        cwi_guardrail_note=cwi_note,
        advisories=advisories,
    )


__all__ = ["NutritionInput", "NutritionPlan", "build_nutrition_plan"]
