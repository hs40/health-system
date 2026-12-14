"""双向 Garmin 官方动作库映射桥（纯计算、零副作用）。

同时索引 ``garmin_exercise_catalog.json``（含 Venu 3 动画标记 ``has_detail``）
与 ``garminconnect.exercises``，覆盖四大动作与拉伸词库：
1. ``sse/catalogs/core_exercises_80.json``
2. ``sse_specialized/catalogs/strength_exercises_unified.json``
3. ``sse_specialized/catalogs/yayog_133_exercises.json``
4. ``sse_specialized/catalogs/walker_135_stretches.json``
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from garminconnect import exercises as gc_exercises

from sse._catalog_loader import load_catalog as load_core_catalog
from sse_specialized._catalog_loader import load_catalog as load_spec_catalog

_BUILTIN_GARMIN_JSON = Path(__file__).parent / "garmin_exercise_catalog.json"

_PATTERN_FALLBACK_CATEGORY: dict[str, str] = {
    "horizontal_push": "PUSH_UP",
    "vertical_push": "SHOULDER_PRESS",
    "horizontal_pull": "ROW",
    "vertical_pull": "PULL_UP",
    "knee_dominant": "SQUAT",
    "hip_dominant": "DEADLIFT",
    "core_linear": "CORE",
    "core_lateral_rotary": "CHOP",
}

_STRETCH_REGION_FALLBACK_CATEGORY: dict[str, str] = {
    "neck_shoulder": "POSE",
    "arm_chest": "POSE",
    "abdomen": "POSE",
    "back_trunk": "POSE",
    "hip_glutes": "POSE",
    "quadriceps": "POSE",
    "hamstrings": "POSE",
    "adductors": "POSE",
    "abductors_itb": "POSE",
    "upper_calf": "CALF_RAISE",
    "lower_calf_achilles": "CALF_RAISE",
    "shin_ankle_foot": "WARM_UP",
}

# 高命中中/英/动作家族 → Garmin 官方候选池（仅保留存在于白名单的键）
_CURATED_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    # 下肢蹲/弓步
    (("goblet squat", "高脚杯深蹲"), "SQUAT/GOBLET_SQUAT"),
    (
        ("bulgarian split squat", "保加利亚分腿蹲", "保加利亚劈腿深蹲"),
        "LUNGE/DUMBBELL_BULGARIAN_SPLIT_SQUAT",
    ),
    (("split squat", "分腿蹲"), "SQUAT/DUMBBELL_SPLIT_SQUAT"),
    (("pistol squat", "手枪深蹲", "手枪蹲", "单腿深蹲"), "SQUAT/PISTOL_SQUAT"),
    (("low-bar back squat", "低杠深蹲", "颈后深蹲", "back squat"), "SQUAT/BARBELL_BACK_SQUAT"),
    (("front squat", "前蹲"), "SQUAT/BARBELL_FRONT_SQUAT"),
    (("overhead squat", "过顶深蹲"), "SQUAT/RUCK_OVERHEAD_SQUAT"),
    (("box squat", "箱式深蹲"), "SQUAT/BARBELL_BOX_SQUAT"),
    (("sumo squat", "相扑深蹲"), "SQUAT/SUMO_SQUAT"),
    (("sissy squat", "西西深蹲"), "SQUAT/SIFF_SQUAT"),
    (("wall squat", "靠墙静蹲"), "SQUAT/WALL_SQUAT"),
    (("jump squat", "jumping", "跳跃", "跳箱", "squat jumps"), "SQUAT/JUMP_SQUAT"),
    (("step-up", "登阶"), "SQUAT/DUMBBELL_STEP_UP"),
    (("reverse lunge", "后撤箭步蹲", "后箭步"), "LUNGE/REVERSE_LUNGE"),
    (("side lunge", "lateral lunge", "侧弓步", "侧箭步"), "LUNGE/SIDE_LUNGE"),
    (("lunge", "箭步蹲", "静箭步"), "LUNGE/DUMBBELL_LUNGE"),
    (
        (
            "air squat", "full squat", "squat", "深蹲",
            "徒手深蹲", "完全深蹲", "窄距深蹲", "宽距深蹲", "过顶蹲",
        ),
        "SQUAT/SQUAT",
    ),
    # 髋主导/后链/臀腿
    (("romanian deadlift", "rdl", "罗马尼亚硬拉"), "DEADLIFT/BARBELL_ROMANIAN_DEADLIFT"),
    (
        ("single-leg romanian", "单腿罗马尼亚硬拉", "单腿硬拉"),
        "DEADLIFT/SINGLE_LEG_ROMANIAN_DEADLIFT",
    ),
    (("deadlift", "传统硬拉", "硬拉"), "DEADLIFT/BARBELL_DEADLIFT"),
    (("good morning", "早安式", "早上好"), "HYPEREXTENSION/BARBELL_GOOD_MORNING"),
    (("power clean", "高翻"), "OLYMPIC_LIFT/BARBELL_POWER_CLEAN"),
    (("power snatch", "高抓"), "OLYMPIC_LIFT/BARBELL_POWER_SNATCH"),
    (("russian leg curl", "nordic", "俄罗斯腿弯举", "北欧"), "LEG_CURL/NORDIC_HAMSTRING_CURL"),
    (("leg curl", "腿弯举", "滑动腿弯举", "俯卧屈膝"), "LEG_CURL/SLIDING_LEG_CURL"),
    (("glute-ham raise", "ghr", "臀腿挺身"), "HYPEREXTENSION/GLUTE_HAM_RAISE"),
    (("back extension", "背伸展"), "HYPEREXTENSION/BACK_EXTENSION"),
    (("reverse hyper", "反向山羊挺身"), "HYPEREXTENSION/REVERSE_HYPEREXTENSION"),
    (
        ("single-leg hip thrust", "single-leg glute bridge", "单腿臀桥", "单腿臀推"),
        "HIP_RAISE/SINGLE_LEG_HIP_RAISE",
    ),
    (("hip thrust", "glute bridge", "臀桥", "臀推", "肩抬高臀推"), "HIP_RAISE/HIP_RAISE"),
    (("clam", "贝壳"), "HIP_STABILITY/CLAM_SHELLS"),
    (("bird dog", "鸟狗"), "CORE/BIRD_DOG"),
    (("superman", "超人"), "HYPEREXTENSION/SUPERMAN"),
    # 推类
    (("floor press", "地板卧推"), "BENCH_PRESS/DUMBBELL_FLOOR_PRESS"),
    (("bench press", "平板卧推", "卧推"), "BENCH_PRESS/BARBELL_BENCH_PRESS"),
    (
        (
            "dumbbell shoulder press", "overhead dumbbell press",
            "双哑铃肩上推举", "哑铃肩上推举", "哑铃过顶推举", "哑铃推举",
        ),
        "SHOULDER_PRESS/DUMBBELL_SHOULDER_PRESS",
    ),
    (
        ("overhead barbell press", "strict press", "站姿杠铃推举", "站姿推举", "推举"),
        "SHOULDER_PRESS/BARBELL_SHOULDER_PRESS",
    ),
    (("pike push-up", "派克俯卧撑", "倒立撑", "handstand"), "PUSH_UP/PIKE_PUSH_UP"),
    (
        (
            "close hands push-up", "close-grip push-up", "narrow push-up",
            "窄距上斜俯卧撑", "窄距俯卧撑",
        ),
        "PUSH_UP/CLOSE_HANDS_PUSH_UP",
    ),
    (
        ("diamond", "narrow triceps push-up", "钻石", "三头俯卧撑"),
        "PUSH_UP/DIAMOND_PUSH_UP",
    ),
    (("clap", "explosive", "拍掌俯卧撑", "爆发俯卧撑", "俯卧弹"), "PUSH_UP/EXPLOSIVE_PUSH_UP"),
    (("push-up", "pushup", "俯卧撑"), "PUSH_UP/PUSH_UP"),
    (("dip", "臂屈伸"), "TRICEPS_EXTENSION/BENCH_DIP"),
    (("triceps extension", "三头臂屈伸"), "TRICEPS_EXTENSION/BODYWEIGHT_TRICEPS_EXTENSION"),
    # 拉类
    (("chin-up", "反手引体", "反握引体"), "PULL_UP/CHIN_UP"),
    (("pull-up", "pullup", "引体向上", "悬吊"), "PULL_UP/PULL_UP"),
    (("pendlay row", "barbell row", "潘德雷划船", "杠铃划船"), "ROW/BARBELL_ROW"),
    (("one-arm", "single-arm", "单臂哑铃划船", "单臂反向划船"), "ROW/ONE_ARM_BENT_OVER_ROW"),
    (("inverted row", "反向划船", "引体向前"), "ROW/INVERTED_ROW"),
    (("face pull", "面拉"), "ROW/CABLE_FACE_PULL"),
    (("farmer", "农夫行走"), "CARRY/FARMERS_WALK"),
    # 核心与小腿
    (("side plank", "侧平板", "侧桥"), "PLANK/SIDE_PLANK"),
    (("mountain climber", "登山跑"), "PLANK/MOUNTAIN_CLIMBER"),
    (("rollout", "ab wheel", "健腹轮", "滑动展体"), "CORE/KNEELING_AB_WHEEL"),
    (("dead bug", "死虫"), "HIP_STABILITY/DEAD_BUG"),
    (("plank", "前平板", "平板支撑"), "PLANK/PLANK"),
    (("russian twist", "俄式转体"), "CORE/RUSSIAN_TWIST"),
    (("bicycle", "空中自行车", "仰卧单车"), "CRUNCH/BICYCLE_CRUNCH"),
    (("hanging leg raise", "悬垂举腿", "悬垂屈膝", "举腿"), "LEG_RAISE/HANGING_LEG_RAISE"),
    (("leg raise", "平卧举腿", "直腿举腿", "仰卧抬腿"), "LEG_RAISE/LYING_STRAIGHT_LEG_RAISE"),
    (("sit-up", "仰卧起坐"), "SIT_UP/SIT_UP"),
    (("crunch", "卷腹"), "CRUNCH/CRUNCH"),
    (("burpee", "波比"), "CARDIO/BURPEE"),
    (("jumping jack", "开合跳"), "CARDIO/JUMPING_JACKS"),
    (("bear crawl", "熊爬", "熊步", "鳄鱼爬", "蟹行"), "CARDIO/CARDIO_CORE_CRAWL"),
    (("calf raise", "提踵"), "CALF_RAISE/SINGLE_LEG_STANDING_CALF_RAISE"),
    # RAMP 动态热身与激活
    (("walkout", "inchworm", "手足爬行", "支撑行走"), "WARM_UP/WALKOUT"),
    (("elbow to foot", "spiderman lunge", "蜘蛛爬", "肘触脚弓步"), "WARM_UP/ELBOW_TO_FOOT_LUNGE"),
    (("y-t-w", "ytwl", "俯卧 y", "地板 y"), "SHOULDER_STABILITY/FLOOR_Y_RAISE"),
    (("四足髋外旋", "跪姿髋", "quadruped hip"), "HIP_STABILITY/QUADRUPED_HIP_EXTENSION"),
    (("walking high knees", "高抬腿", "快步踏步"), "WARM_UP/WALKING_HIGH_KNEES"),
    # 拉伸 / 瑜伽姿态 / 放松
    (("cobra", "眼镜蛇"), "POSE/BABY_COBRA"),
    (("cat", "猫式", "拱背"), "POSE/CAT"),
    (("cow", "牛式", "塌腰"), "POSE/COW"),
    (("背阔婴儿", "婴儿延伸", "婴儿式伸展", "childs pose stretch"), "WARM_UP/STRETCH_CHILDS_POSE"),
    (("child", "婴儿"), "POSE/CHILDS"),
    (("butterfly", "bound angle", "蝴蝶", "束角", "双足相对"), "POSE/BOUND_ANGLE"),
    (("4字臀肌", "4字", "figure 4", "梨状肌", "piriformis"), "WARM_UP/STRETCH_LYING_PIRIFORMIS"),
    (("pigeon", "鸽式"), "WARM_UP/STRETCH_PIGEON_POSE"),
    (("downward", "下犬"), "POSE/DOWNWARD_FACING_DOG"),
    (("calf stretch", "heel drop", "heel back calf", "小腿上部拉伸"), "CALF_RAISE/CALF_RAISE"),
    (("achilles stretch", "跟腱", "比目鱼肌拉伸"), "CALF_RAISE/SEATED_CALF_RAISE"),
    (("knee-to-chest", "抱膝"), "WARM_UP/WALKING_KNEE_HUGS"),
    (("hamstring stretch", "腘绳肌拉伸"), "POSE/STANDING_FORWARD_BEND"),
    (("quad stretch", "股四头"), "WARM_UP/STRETCH_QUAD"),
    (("胸大肌", "展胸", "胸肌伸展", "pectoral stretch"), "WARM_UP/STRETCH_PECTORAL"),
    (("仰卧扭转", "脊椎扭转", "脊柱扭转", "spinal twist"), "WARM_UP/STRETCH_LYING_SPINAL_TWIST"),
    (("髂腰肌", "髋屈肌", "hip flexor"), "WARM_UP/STRETCH_LUNGING_HIP_FLEXOR"),
    (("腹式", "延长呼气", "副交感", "摊尸式", "corpse"), "POSE/CORPSE"),
    (("neck stretch", "颈部"), "WARM_UP/NECK_ROTATIONS"),
    (("ankle rotation", "踝关节环绕"), "WARM_UP/ANKLE_CIRCLES"),
)

_STOP_WORDS = frozenset({
    "the", "and", "with", "on", "to", "in", "of", "from", "w", "a",
    "stretch", "exercise", "short", "lever", "standard", "full",
})


@dataclass(frozen=True, slots=True)
class GarminExerciseMapping:
    """双向 Garmin 动作库映射结果（严禁编造非法 exerciseName）。"""

    garmin_category: str
    garmin_exercise_name: str
    has_watch_animation: bool
    match_level: Literal["exact", "category_fallback"]


def _norm_tokens(text: str) -> set[str]:
    s = text.lower().replace("-", " ").replace("_", " ")
    toks = [t for t in re.findall(r"[a-z0-9]+", s) if t not in _STOP_WORDS and len(t) > 1]
    return set(toks)


@lru_cache(maxsize=1)
def _official_whitelist() -> tuple[dict[str, dict[str, Any]], frozenset[str]]:
    entries: dict[str, dict[str, Any]] = {}
    cats: set[str] = set()

    if _BUILTIN_GARMIN_JSON.exists():
        raw = json.loads(_BUILTIN_GARMIN_JSON.read_text(encoding="utf-8"))
        for key, item in (raw.get("exercises") or {}).items():
            if not isinstance(item, dict) or "/" not in key:
                continue
            cat = str(item.get("category") or key.split("/", 1)[0]).strip()
            sub = str(item.get("sub_category") or key.split("/", 1)[1]).strip()
            if not cat or not sub:
                continue
            cats.add(cat)
            entries[f"{cat}/{sub}"] = {
                "category": cat,
                "exercise": sub,
                "name_en": str(item.get("name_en") or sub.replace("_", " ")),
                "name_zh": str(item.get("name_zh") or ""),
                "has_detail": bool(item.get("has_detail")),
                "tokens": _norm_tokens(str(item.get("name_en") or sub)),
            }

    cats.update(str(c) for c in gc_exercises.CATEGORIES)
    for ex in gc_exercises.EXERCISES:
        cat = str(ex.get("category") or "").strip()
        sub = str(ex.get("exercise") or "").strip()
        if not cat or not sub:
            continue
        cats.add(cat)
        full_key = f"{cat}/{sub}"
        if full_key not in entries:
            entries[full_key] = {
                "category": cat,
                "exercise": sub,
                "name_en": str(ex.get("name") or sub.replace("_", " ")),
                "name_zh": "",
                "has_detail": False,
                "tokens": _norm_tokens(str(ex.get("name") or sub)),
            }

    return entries, frozenset(cats)


def is_valid_garmin_key(category: str, exercise_name: str = "") -> bool:
    """校验 (category, exerciseName) 是否严格存在于 Garmin 官方白名单。"""
    entries, cats = _official_whitelist()
    if category not in cats:
        return False
    if not exercise_name:
        return True
    return f"{category}/{exercise_name}" in entries


def _infer_category_fallback(
    text_lower: str,
    *,
    pattern_8: str | None = None,
    region_code: str | None = None,
    is_stretch: bool = False,
) -> str:
    _, valid_cats = _official_whitelist()
    if is_stretch:
        if region_code and region_code in _STRETCH_REGION_FALLBACK_CATEGORY:
            cand = _STRETCH_REGION_FALLBACK_CATEGORY[region_code]
            if cand in valid_cats:
                return cand
        return "POSE" if "POSE" in valid_cats else "WARM_UP"
    if pattern_8 and pattern_8 in _PATTERN_FALLBACK_CATEGORY:
        cand = _PATTERN_FALLBACK_CATEGORY[pattern_8]
        if cand in valid_cats:
            return cand
    for kws, cat in (
        (("squat", "深蹲", "pistol", "手枪"), "SQUAT"),
        (("lunge", "箭步", "分腿"), "LUNGE"),
        (("deadlift", "rdl", "硬拉", "早安"), "DEADLIFT"),
        (("hip thrust", "bridge", "臀桥", "臀推"), "HIP_RAISE"),
        (("bench", "卧推"), "BENCH_PRESS"),
        (("push-up", "pushup", "俯卧撑"), "PUSH_UP"),
        (("press", "推举"), "SHOULDER_PRESS"),
        (("pull-up", "chin-up", "引体", "死挂", "悬吊"), "PULL_UP"),
        (("row", "划船", "面拉"), "ROW"),
        (("plank", "平板", "侧桥"), "PLANK"),
        (("crunch", "卷腹"), "CRUNCH"),
        (("leg raise", "举腿"), "LEG_RAISE"),
        (("calf", "提踵"), "CALF_RAISE"),
        (("crawl", "爬", "burpee", "波比", "jumping"), "CARDIO"),
        (("stretch", "拉伸", "pose", "松解"), "POSE"),
    ):
        if any(k in text_lower for k in kws) and cat in valid_cats:
            return cat
    return "CORE" if "CORE" in valid_cats else sorted(valid_cats)[0]


def map_exercise(
    name_or_id: str,
    *,
    pattern_8: str | None = None,
    name_en: str | None = None,
    name_zh: str | None = None,
    region_code: str | None = None,
    is_stretch: bool = False,
) -> GarminExerciseMapping:
    """将标准/专项/拉伸动作映射至 Garmin 官方库，优先选择 ``has_detail=True`` 示范动画。"""
    entries, _ = _official_whitelist()
    combined = " ".join(x for x in (name_or_id, name_en or "", name_zh or "") if x).strip()
    combined_low = combined.lower()

    # 1. 若输入本身已是合法 CATEGORY/SUB_CATEGORY
    if "/" in name_or_id and name_or_id.strip() in entries:
        e = entries[name_or_id.strip()]
        return GarminExerciseMapping(
            garmin_category=e["category"],
            garmin_exercise_name=e["exercise"],
            has_watch_animation=bool(e["has_detail"]),
            match_level="exact",
        )

    # 2. 先查策展别名表（仅保留在官方白名单中出现的键；明确变式不被泛化默认动作覆盖）
    _specific_variants = frozenset({"PUSH_UP/CLOSE_HANDS_PUSH_UP", "SQUAT/SUMO_SQUAT"})
    candidates: list[tuple[int, float, dict[str, Any]]] = []
    for kws, key in _CURATED_ALIASES:
        if any(kw in combined_low for kw in kws) and key in entries:
            e = entries[key]
            prio = 2 if key in _specific_variants else (1 if e["has_detail"] else 0)
            candidates.append((prio, 1.0, e))

    # 3. 检查 garminconnect.exercises.resolve/find 与全量 token 匹配（优先 has_detail=True）
    if name_en:
        gc_hit = gc_exercises.resolve(name_en)
        if gc_hit:
            key = f"{gc_hit['category']}/{gc_hit['exercise']}"
            if key in entries:
                e = entries[key]
                candidates.append((1 if e["has_detail"] else 0, 0.99, e))

    q_toks = _norm_tokens(name_en or name_or_id)
    if len(q_toks) >= 2:
        for e in entries.values():
            if not e["tokens"]:
                continue
            inter = len(q_toks & e["tokens"])
            if inter == 0:
                continue
            union = len(q_toks | e["tokens"])
            score = inter / union
            if score >= 0.65 or (q_toks == e["tokens"]):
                candidates.append((1 if e["has_detail"] else 0, score, e))

    # 中文精确子串匹配（优先 has_detail=True）
    zh_target = (name_zh or name_or_id).strip()
    if zh_target and any("\u4e00" <= c <= "\u9fff" for c in zh_target):
        for e in entries.values():
            ez = e["name_zh"]
            if ez and (ez == zh_target or (len(ez) >= 2 and ez in zh_target)):
                candidates.append((1 if e["has_detail"] else 0, 0.90, e))

    if candidates:
        candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
        best = candidates[0][2]
        return GarminExerciseMapping(
            garmin_category=best["category"],
            garmin_exercise_name=best["exercise"],
            has_watch_animation=bool(best["has_detail"]),
            match_level="exact",
        )

    # 4. 安全降级为合法 category-only（exerciseName=""）
    fb_cat = _infer_category_fallback(
        combined_low, pattern_8=pattern_8, region_code=region_code, is_stretch=is_stretch
    )
    return GarminExerciseMapping(
        garmin_category=fb_cat,
        garmin_exercise_name="",
        has_watch_animation=False,
        match_level="category_fallback",
    )


def bridge_coverage_report() -> dict[str, Any]:
    """统计 4 套动作/拉伸词库的 Garmin 官方映射覆盖率与合法性校验（0 非法键）。"""
    core_items = load_core_catalog("core_exercises_80.json")["exercises"]
    unified_items = load_spec_catalog("strength_exercises_unified.json")["exercises"]
    yayog_items = load_spec_catalog("yayog_133_exercises.json")["nodes"]
    walker_items = load_spec_catalog("walker_135_stretches.json")["stretches"]

    datasets: list[tuple[str, list[GarminExerciseMapping]]] = []
    datasets.append((
        "core_exercises_80",
        [
            map_exercise(
                it["exercise_id"],
                pattern_8=it.get("movement_pattern_8"),
                name_en=it.get("name_en"),
                name_zh=it.get("name_zh"),
            )
            for it in core_items
        ],
    ))
    datasets.append((
        "strength_exercises_unified",
        [
            map_exercise(
                it["exercise_id"],
                pattern_8=it.get("movement_pattern_8"),
                name_en=it.get("name_en"),
                name_zh=it.get("name_zh"),
            )
            for it in unified_items
        ],
    ))
    _yayog_pat = {
        "push": "horizontal_push", "pull": "horizontal_pull",
        "legs": "knee_dominant", "core": "core_linear",
    }
    datasets.append((
        "yayog_133_exercises",
        [
            map_exercise(
                it["name_zh"],
                pattern_8=_yayog_pat.get(it.get("category", "")),
                name_zh=it["name_zh"],
            )
            for it in yayog_items
        ],
    ))
    datasets.append((
        "walker_135_stretches",
        [
            map_exercise(
                it["stretch_id"],
                name_en=it.get("name_en"),
                name_zh=it.get("name_zh"),
                region_code=it.get("region_code"),
                is_stretch=True,
            )
            for it in walker_items
        ],
    ))

    report: dict[str, Any] = {"catalogs": {}, "overall": {}}
    tot_n = tot_exact = tot_fb = tot_anim = tot_inv = 0
    for name, mappings in datasets:
        n = len(mappings)
        exact = sum(1 for m in mappings if m.match_level == "exact")
        fb = n - exact
        anim = sum(1 for m in mappings if m.has_watch_animation)
        inv = sum(
            1
            for m in mappings
            if not is_valid_garmin_key(m.garmin_category, m.garmin_exercise_name)
        )
        report["catalogs"][name] = {
            "total": n,
            "exact": exact,
            "exact_pct": round(exact / n * 100.0, 2) if n else 0.0,
            "category_fallback": fb,
            "category_fallback_pct": round(fb / n * 100.0, 2) if n else 0.0,
            "has_watch_animation": anim,
            "invalid_keys": inv,
        }
        tot_n += n
        tot_exact += exact
        tot_fb += fb
        tot_anim += anim
        tot_inv += inv

    report["overall"] = {
        "total": tot_n,
        "exact": tot_exact,
        "exact_pct": round(tot_exact / tot_n * 100.0, 2) if tot_n else 0.0,
        "category_fallback": tot_fb,
        "category_fallback_pct": round(tot_fb / tot_n * 100.0, 2) if tot_n else 0.0,
        "has_watch_animation": tot_anim,
        "invalid_keys": tot_inv,
    }
    return report


__all__ = [
    "GarminExerciseMapping",
    "bridge_coverage_report",
    "is_valid_garmin_key",
    "map_exercise",
]
