"""RAMP 动态热身与练后/休息日静态拉伸处方（纯计算、无 IO）。

依据 `[Kovacs, 第1-3篇]`、`[Verstegen, Movement Prep / Prehab]` 与 `[NSCA-Endurance, 第8章]`：
- 练前严禁静力拉伸（急性力量/爆发力下降可达 30%，持续 ~60 min）；
- 全部热身按 RAMP（Raise -> Activate & Mobilize -> Potentiate）多步段构造；
- 全部静态拉伸落位练后 Cooldown（15-30s x 2-4 组）与休息日，支撑柔韧度 18% 年权重。
"""

from __future__ import annotations

from typing import Any

from app.domain.training_profile import TrainingProfile, zone_bounds

RUNNING_TECHNIQUE_DRILLS_TIER1: tuple[str, ...] = (
    "计量步数跑（目标 176-180 spm）",
    "坐姿 90° 矢状面摆臂（3×20-30s）",
    "原地高抬腿与踢踏步（短触地、勾脚尖）",
    "大步幅流畅加速（4×20s Strides，无氧但不力竭）",
)


def build_ramp_warmup(
    kind: str,
    *,
    profile: TrainingProfile | None = None,
    total_sec: int | None = None,
) -> list[dict[str, Any]]:
    """构造 2-3 段 RAMP 动态热身（绝不包含静态/静力拉伸）。"""
    prof = profile or TrainingProfile()
    z1 = zone_bounds("Z1", prof) or (116, 129)

    if kind == "run_interval":
        raise_s = 240
        mob_s = 150
        pot_s = 120
        if total_sec is not None and total_sec >= 360:
            raise_s = max(120, int(round(total_sec * 0.45)))
            mob_s = max(90, int(round(total_sec * 0.30)))
            pot_s = max(90, total_sec - raise_s - mob_s)
        return [
            {
                "name": f"RAMP-升温：慢跑预热 ({z1[0]}~{z1[1]} bpm)",
                "duration_sec": raise_s,
                "hr_zone": 1,
                "hr_low": z1[0],
                "hr_high": z1[1],
            },
            {
                "name": "RAMP-激活与灵活：手足爬行×4 + 蜘蛛爬×4/侧 + 动态蝎子摆尾 + 跪步转体",
                "duration_sec": mob_s,
            },
            {
                "name": "RAMP-神经潜能：踢踏步 2×20m + 高抬腿跳 + A-Skip 提膝踏跳",
                "duration_sec": pot_s,
            },
        ]

    if kind == "strength":
        raise_s, mob_s, prehab_s = 120, 120, 120
        if total_sec is not None and total_sec >= 240:
            raise_s = max(60, total_sec // 3)
            mob_s = max(60, total_sec // 3)
            prehab_s = max(60, total_sec - raise_s - mob_s)
        return [
            {
                "name": "RAMP-升温：原地快步踏步与轻开合跳（升肌温不疲劳）",
                "duration_sec": raise_s,
                "hr_zone": 1,
            },
            {
                "name": "RAMP-动态灵活：手足爬行×4 + 蜘蛛爬×4/侧 + 相扑深蹲×6 + 徒手过顶蹲×8",
                "duration_sec": mob_s,
            },
            {
                "name": "RAMP-Prehab 肩髋开关：俯卧 Y-T-W-L×8 + 单腿臀桥×8/侧 + 四足髋外旋×6/侧",
                "duration_sec": prehab_s,
            },
        ]

    if kind == "indoor_cardio":
        raise_s = 120
        mob_s = 180
        if total_sec is not None and total_sec >= 180:
            raise_s = max(60, int(round(total_sec * 0.4)))
            mob_s = max(90, total_sec - raise_s)
        return [
            {
                "name": "RAMP-升温：原地摆臂踏步渐进预热",
                "duration_sec": raise_s,
                "hr_zone": 1,
            },
            {
                "name": "RAMP-动态激活：肩髋踝关节动态链 + 抱膝走 + 侧弓步",
                "duration_sec": mob_s,
            },
        ]

    # 默认 run_easy
    raise_s = 180
    mob_s = 120
    if total_sec is not None and total_sec >= 180:
        raise_s = max(90, int(round(total_sec * 0.6)))
        mob_s = max(60, total_sec - raise_s)
    return [
        {
            "name": f"RAMP-升温：慢走至超慢跑预热 ({z1[0]}~{z1[1]} bpm)",
            "duration_sec": raise_s,
            "hr_zone": 1,
            "hr_low": z1[0],
            "hr_high": z1[1],
        },
        {
            "name": "RAMP-踝髋动态链：提踵走 + 脚跟走 + 抱膝走(2s) + 行进股四头动态伸展 + 侧弓步",
            "duration_sec": mob_s,
        },
    ]


def build_static_cooldown(kind: str, *, total_sec: int | None = None) -> list[dict[str, Any]]:
    """构造练后冷身步行与静态/AIS 拉伸序列（柔韧度 18% 核心执行阵地）。"""
    if kind == "strength":
        stretch_s = 480 if total_sec is None else max(180, total_sec - 120)
        breath_s = 120 if total_sec is None else max(60, total_sec - stretch_s)
        return [
            {
                "name": "力量后静态拉伸：胸大肌展胸 + 背阔婴儿延伸 + 4字臀肌 + 仰卧扭转（各30s×2）",
                "duration_sec": stretch_s,
            },
            {
                "name": "副交感收尾：腹式三腔延长呼气（呼气长于吸气，促 19:30 前心率体温回落）",
                "duration_sec": breath_s,
            },
        ]

    if kind == "indoor_cardio":
        walk_s = 120
        stretch_s = 240 if total_sec is None else max(120, total_sec - walk_s)
        return [
            {"name": "原地缓步慢走降心率", "duration_sec": walk_s},
            {
                "name": "静态拉伸：小腿腓肠/比目鱼肌 + 腘绳肌 AIS + 髂腰肌 + 胸背展伸（各30s×2）",
                "duration_sec": stretch_s,
            },
        ]

    # running / default
    walk_s = 120
    stretch_s = 330 if total_sec is None else max(120, total_sec - walk_s)
    return [
        {"name": "冷身慢走降心率（防下肢静脉血池滞留）", "duration_sec": walk_s},
        {
            "name": (
                "跑后下肢静态拉伸：比目鱼/腓肠肌 + 腘绳肌 + "
                "半跪髂腰肌 + 股四头 + 梨状肌（30s×2）"
            ),
            "duration_sec": stretch_s,
        },
    ]


def build_rest_day_flexibility_note() -> str:
    """休息日 15 min 主动柔韧再生微处方（保障 4 练周亦达标 15-18% 柔韧时间占比）。"""
    return (
        "恢复日柔韧微处方（15-20min）：靠墙踝背屈动态 2×10/侧 + "
        "仰卧腘绳肌 AIS（呼气牵伸 2s×10/侧）+ 半跪髂腰肌静拉 30s×2 + 仰卧束角式呼吸放松 5min。"
    )
