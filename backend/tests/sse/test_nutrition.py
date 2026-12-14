"""确定性运动营养与补水决策树单测（SSE 纯计算层）。"""

from __future__ import annotations

from sse.nutrition import NutritionInput, build_nutrition_plan
from sse.schemas import PrimaryGoal, SportModality


def test_strength_nutrition_protein_and_cr09_cwi_guardrail() -> None:
    plan = build_nutrition_plan(
        NutritionInput(
            body_mass_kg=75.0,
            modality=SportModality.STRENGTH,
            primary_goal=PrimaryGoal.HYPERTROPHY,
            duration_min=60.0,
            intensity_zone="Z3",
        )
    )
    assert plan.protein_g_per_kg_range == (1.7, 2.2)
    assert plan.protein_grams_range == (128, 165)
    assert "CR-09" in plan.cwi_guardrail_note
    assert any("CR-09" in a for a in plan.advisories)


def test_endurance_hydration_150pct_sodium_500mg_and_45min_window() -> None:
    plan = build_nutrition_plan(
        NutritionInput(
            body_mass_kg=70.0,
            modality=SportModality.RUNNING,
            primary_goal=PrimaryGoal.ENDURANCE_PERFORMANCE,
            duration_min=90.0,
            intensity_zone="Z3",
            sweat_loss_l=1.2,
            ambient_temp_c=28.0,
        )
    )
    assert plan.protein_g_per_kg_range == (1.2, 1.7)
    assert plan.hydration_ml == 1800
    assert plan.sodium_mg_per_l == 500
    assert "45 min" in plan.post_workout_window_note


def test_fat_loss_short_low_intensity_blocks_sugary_drink() -> None:
    plan = build_nutrition_plan(
        NutritionInput(
            body_mass_kg=72.0,
            modality=SportModality.RUNNING,
            primary_goal=PrimaryGoal.BODY_COMP_HEALTH,
            duration_min=40.0,
            intensity_zone="Z2",
            is_fat_loss_phase=True,
        )
    )
    assert plan.cho_g_per_kg_range == (3.0, 4.5)
    assert any("严禁额外含糖运动饮料" in a for a in plan.advisories)
