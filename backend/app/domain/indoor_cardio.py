"""无器械恶劣天气室内有氧训练库（纯计算、无 IO，兼容 Garmin Venu 3 推送）。

设计约束：
- 用户真实器材仅为：户外跑步、居家引体单杠、可调哑铃、徒手自重（可自备跳绳）。
- 家里**没有**动感单车、椭圆机、跑步机、划船机或骑行台，任何地方不得生成上述器械课表。
- 所有课表严格使用 ``Sport.INDOOR_CARDIO``（对应 Garmin ``cardio_training``），
  热身采用 RAMP 动态激活，冷身采用静态拉伸，不混入室外跑步动力学评估曲线。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain.adjustment import apply_adjustment_name
from app.domain.training_profile import TrainingProfile, zone_bounds
from app.domain.warmup_templates import build_ramp_warmup, build_static_cooldown
from app.schemas.domain import TrainingSession
from app.schemas.enums import SessionStatus, Sport

FORBIDDEN_CARDIO_EQUIPMENT: tuple[str, ...] = (
    "动感单车",
    "单车",
    "椭圆机",
    "跑步机",
    "划船机",
    "骑行台",
    "骑行",
)

NO_EQUIPMENT_CARDIO_PROMPT_HINT = (
    "用户家中只有引体单杠、可调哑铃和徒手自重，【没有】动感单车、椭圆机、跑步机或划船机；"
    "安排 indoorCardio（室内有氧）或天气转室内替代训练时，只能编排居家无器械徒手有氧循环"
    "（如微弹跳原地慢跑/节拍轻跳绳、Verstegen ESD 跑跳交替、"
    "无器械高抬腿/低冲波比、楼梯上爬慢下、原地摆臂快走等），"
    "严禁出现单车、椭圆机、跑步机、划船机、骑行等家中不存在的有氧器械。"
)


def _iter_step_names(steps: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("name"):
            names.append(str(step["name"]))
        sub = step.get("steps")
        if isinstance(sub, list):
            names.extend(_iter_step_names(sub))
    return names


def has_forbidden_cardio_equipment(session: TrainingSession) -> list[str]:
    """检查课表名称与步骤中是否出现家中不存在的有氧器械名称。"""
    texts = [
        session.name,
        *_iter_step_names(session.warmup),
        *_iter_step_names(session.main),
        *_iter_step_names(session.cooldown),
    ]
    combined = " ".join(t for t in texts if t)
    hits: list[str] = []
    for kw in FORBIDDEN_CARDIO_EQUIPMENT:
        if kw in combined and kw not in hits:
            hits.append(kw)
    return hits


def _format_name(day: dt.date, title: str, *, adjusted: bool) -> str:
    prefix = day.strftime("%m%d")
    body = f"{prefix}-{title}" if not title.startswith(prefix) else title
    return apply_adjustment_name("", body) if adjusted else body


def _z_bpm_text(zone: str, profile: TrainingProfile) -> str:
    bounds = zone_bounds(zone, profile)
    return f"@{bounds[0]}~{bounds[1]}" if bounds else f"@{zone}"


def _calc_rounds(main_sec: int, round_sec: int, *, min_r: int = 3, max_r: int = 10) -> int:
    return max(min_r, min(max_r, int(round(main_sec / round_sec))))


def build_no_equipment_indoor_cardio(
    day: dt.date,
    *,
    duration_min: int,
    profile: TrainingProfile,
    target_zone: str = "Z2",
    easy_only: bool = False,
    adjusted: bool = True,
    mode_hint: str | None = None,
) -> TrainingSession:
    """生成可直接推送至 Garmin Venu 3 的 5 档无器械室内有氧课表（蓝图 §4.5）。"""
    z1 = zone_bounds("Z1", profile) or (116, 129)
    z2 = zone_bounds("Z2", profile) or (129, 142)
    z3 = zone_bounds("Z3", profile) or (142, 154)
    z4 = zone_bounds("Z4", profile) or (154, 167)
    dur = max(20, min(profile.session_max_minutes, int(duration_min)))

    # 1) 替代 P2 / 降级再生：纯低冲击稳态走步 + Rountree 呼吸灵活性（<=35 min，零跳跃）
    if easy_only or dur <= 35:
        capped = min(35, dur)
        warm_sec = 240
        cool_sec = 300
        main_sec = max(600, capped * 60 - warm_sec - cool_sec)
        part1 = int(round(main_sec * 0.6))
        part2 = max(180, main_sec - part1)
        title = f"居家低冲再生走步与呼吸灵活性 {capped}min {_z_bpm_text('Z1', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z2",
            duration_min=capped,
            warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
            main=[
                {
                    "name": f"原地低冲快走摆臂（<=55% HRmax 谈话自如 {z1[0]}~{z2[1]} bpm）",
                    "duration_sec": part1,
                    "hr_zone": 2,
                    "hr_low": z1[0],
                    "hr_high": z2[1],
                },
                {
                    "name": f"侧步踏步与温和抬膝（零跳跃 {z1[0]}~{z2[1]} bpm）",
                    "duration_sec": part2,
                    "hr_zone": 2,
                    "hr_low": z1[0],
                    "hr_high": z2[1],
                },
            ],
            cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    # 2) 替代 C / D：高功率 ESD 间歇或楼道上爬间歇（Z4/Z5）
    if target_zone in ("Z4", "Z5") or mode_hint == "hiit_esd":
        warm_sec = 360
        cool_sec = 360
        main_sec = max(900, dur * 60 - warm_sec - cool_sec)
        rounds = _calc_rounds(main_sec, 270, min_r=4, max_r=6)
        total_min = max(dur, (warm_sec + rounds * 270 + cool_sec) // 60)
        total_min = min(profile.session_max_minutes, total_min)
        title = f"居家无器械ESD高功率心肺间歇 {total_min}min {_z_bpm_text('Z4', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z4",
            duration_min=total_min,
            warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
            main=[
                {
                    "repeat": rounds,
                    "steps": [
                        {
                            "kind": "interval",
                            "name": (
                                f"快频高抬腿/去俯卧撑半波比/登山跑或楼道快步上爬"
                                f" ({z4[0]}~{z4[1]} bpm)"
                            ),
                            "duration_sec": 150,
                            "hr_zone": 4,
                            "hr_low": z4[0],
                            "hr_high": z4[1],
                        },
                        {
                            "kind": "recovery",
                            "name": f"原地步行调整（若爬楼请乘梯或慢扶下 {z2[0]}~{z2[1]} bpm）",
                            "duration_sec": 120,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                    ],
                }
            ],
            cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    # 3) 替代 B：Verstegen ESD 变速/法特莱克跑跳交替（Z3）
    if target_zone == "Z3" or mode_hint == "fartlek_esd":
        warm_sec = 300
        cool_sec = 360
        main_sec = max(900, dur * 60 - warm_sec - cool_sec)
        rounds = _calc_rounds(main_sec, 180, min_r=6, max_r=10)
        total_min = min(profile.session_max_minutes, (warm_sec + rounds * 180 + cool_sec) // 60)
        title = f"居家ESD动态变奏循环 {total_min}min {_z_bpm_text('Z3', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z3",
            duration_min=total_min,
            warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
            main=[
                {
                    "repeat": rounds,
                    "steps": [
                        {
                            "kind": "interval",
                            "name": f"轻快开合跳/高抬腿40s+快踏步20s ({z3[0]}~{z3[1]} bpm)",
                            "duration_sec": 60,
                            "hr_zone": 3,
                            "hr_low": z3[0],
                            "hr_high": z3[1],
                        },
                        {
                            "kind": "recovery",
                            "name": f"低冲原地慢踏步调整 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 120,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                    ],
                }
            ],
            cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    warm_sec = 300
    cool_sec = 360
    main_sec = max(900, dur * 60 - warm_sec - cool_sec)

    # 4) 替代 E：长时多模块低冲击有氧（>= 48 min 冬季长课，严控单调跳绳 <=25 min）
    if dur >= 48 or mode_hint == "long_indoor":
        block_s = max(360, main_sec // 3)
        title = f"居家多模块低冲击长时有氧 {dur}min {_z_bpm_text('Z2', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z2",
            duration_min=dur,
            warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
            main=[
                {
                    "name": f"模块1：快步原地踏步出拳 ({z2[0]}~{z2[1]} bpm)",
                    "duration_sec": block_s,
                    "hr_zone": 2,
                    "hr_low": z2[0],
                    "hr_high": z2[1],
                },
                {
                    "name": f"模块2：节拍轻跳绳与侧滑步交替 ({z2[0]}~{z2[1]} bpm)",
                    "duration_sec": min(1200, block_s),
                    "hr_zone": 2,
                    "hr_low": z2[0],
                    "hr_high": z2[1],
                },
                {
                    "name": f"模块3：动态核心流动性与原地小步慢跑 ({z2[0]}~{z2[1]} bpm)",
                    "duration_sec": max(300, main_sec - block_s - min(1200, block_s)),
                    "hr_zone": 2,
                    "hr_low": z2[0],
                    "hr_high": z2[1],
                },
            ],
            cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    # 5) 替代 A（Z2 轻松底座）：微弹跳原地慢跑 + 节拍轻跳绳组合
    rounds = _calc_rounds(main_sec, 360, min_r=3, max_r=6)
    total_min = min(profile.session_max_minutes, (warm_sec + rounds * 360 + cool_sec) // 60)
    title = f"居家低冲慢跑与节拍轻跳绳底座 {total_min}min {_z_bpm_text('Z2', profile)}"
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.INDOOR_CARDIO,
        name=_format_name(day, title, adjusted=adjusted),
        target_hr_zone="Z2",
        duration_min=total_min,
        warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
        main=[
            {
                "repeat": rounds,
                "steps": [
                    {
                        "kind": "main",
                        "name": f"节拍轻跳绳或双足高频摆臂踏步 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 180,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                    {
                        "kind": "main",
                        "name": f"原地小步慢跑与宽蹲侧移 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 120,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                    {
                        "kind": "recovery",
                        "name": f"原地轻松步行调整呼吸 ({z1[0]}~{z2[0]} bpm)",
                        "duration_sec": 60,
                        "hr_zone": 1,
                        "hr_low": z1[0],
                        "hr_high": z2[0],
                    },
                ],
            }
        ],
        cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )
