"""无器械恶劣天气室内有氧训练库（纯计算、无 IO，兼容 Garmin Venu 3 推送）。

设计约束：
- 用户真实器材仅为：户外跑步、居家可调哑铃、徒手自重。
- 家里**没有**动感单车、椭圆机、跑步机、划船机或骑行台，任何地方不得生成上述器械课表。
- 所有课表严格使用 ``Sport.INDOOR_CARDIO``（对应 Garmin ``cardio_training``），
  热身/主项/冷身全结构化，支持精确 Karvonen 心率区间与 ``RepeatGroupDTO`` 分段提示。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain.adjustment import apply_adjustment_name
from app.domain.training_profile import TrainingProfile, zone_bounds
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
    "用户家中只有可调哑铃和徒手自重，【没有】动感单车、椭圆机、跑步机或划船机；"
    "安排 indoorCardio（室内有氧）或天气转室内替代训练时，只能编排居家无器械徒手有氧循环"
    "（如原地摆臂踏步、低冲击开合步、原地高抬腿走、站姿空击、慢速支撑登山步等），"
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
) -> TrainingSession:
    """生成可直接推送至 Garmin Venu 3 的无器械室内有氧课表（4 套徒手/低冲击模板）。"""
    z2 = zone_bounds("Z2", profile) or (129, 142)
    z3 = zone_bounds("Z3", profile) or (142, 154)
    dur = max(20, min(profile.session_max_minutes, int(duration_min)))

    # 1) 轻度/降级恢复踏步模板（无 repeat 间歇组，平稳 Z2 有氧）
    if easy_only or dur <= 30:
        warm_sec = 240
        cool_sec = 240
        main_sec = max(600, dur * 60 - warm_sec - cool_sec)
        part1 = int(round(main_sec * 0.6))
        part2 = max(180, main_sec - part1)
        title = f"居家无器械轻度有氧踏步 {dur}min {_z_bpm_text('Z2', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z2",
            duration_min=dur,
            warmup=[{"name": "原地踏步与肩髋踝关节动态激活", "duration_sec": warm_sec}],
            main=[
                {
                    "name": f"原地摆臂快走踏步 ({z2[0]}~{z2[1]} bpm)",
                    "duration_sec": part1,
                    "hr_zone": 2,
                    "hr_low": z2[0],
                    "hr_high": z2[1],
                },
                {
                    "name": f"侧步移动与交替温和抬膝 ({z2[0]}~{z2[1]} bpm)",
                    "duration_sec": part2,
                    "hr_zone": 2,
                    "hr_low": z2[0],
                    "hr_high": z2[1],
                },
            ],
            cooldown=[{"name": "下肢静态拉伸与深呼吸放松", "duration_sec": cool_sec}],
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    # 2) 心肺间歇替代模板（原定 Z3/Z4 跑步遇恶劣天气时，保持 Z3 心肺刺激）
    if target_zone in ("Z3", "Z4", "Z5"):
        warm_sec = 360
        cool_sec = 360
        main_sec = max(900, dur * 60 - warm_sec - cool_sec)
        rounds = _calc_rounds(main_sec, 300, min_r=3, max_r=6)
        total_min = max(dur, (warm_sec + rounds * 300 + cool_sec) // 60)
        title = f"居家无器械有氧间歇循环 {total_min}min {_z_bpm_text('Z3', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z3",
            duration_min=total_min,
            warmup=[{"name": "原地踏步与全身动态关节激活", "duration_sec": warm_sec}],
            main=[
                {
                    "repeat": rounds,
                    "steps": [
                        {
                            "kind": "interval",
                            "name": f"开合步/低冲击半波比/高抬腿交替 ({z3[0]}~{z3[1]} bpm)",
                            "duration_sec": 180,
                            "hr_zone": 3,
                            "hr_low": z3[0],
                            "hr_high": z3[1],
                        },
                        {
                            "kind": "recovery",
                            "name": f"原地摆臂踏步主动恢复 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 120,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                    ],
                }
            ],
            cooldown=[{"name": "全身静态拉伸与降心率腹式呼吸", "duration_sec": cool_sec}],
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    warm_sec = 300
    cool_sec = 300
    main_sec = max(900, dur * 60 - warm_sec - cool_sec)

    # 3) 偶数日：居家低冲击徒手有氧循环（Z2 全程稳定有氧，保护膝踝且噪音极低）
    if day.toordinal() % 2 == 0:
        rounds = _calc_rounds(main_sec, 240, min_r=4, max_r=8)
        total_min = (warm_sec + rounds * 240 + cool_sec) // 60
        title = f"居家低冲击徒手有氧循环 {total_min}min {_z_bpm_text('Z2', profile)}"
        return TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.INDOOR_CARDIO,
            name=_format_name(day, title, adjusted=adjusted),
            target_hr_zone="Z2",
            duration_min=total_min,
            warmup=[{"name": "原地踏步与肩髋踝动态激活", "duration_sec": warm_sec}],
            main=[
                {
                    "repeat": rounds,
                    "steps": [
                        {
                            "kind": "main",
                            "name": f"原地摆臂快走与交叉步踏步 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 90,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                        {
                            "kind": "main",
                            "name": f"徒手浅蹲与侧步移动 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 60,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                        {
                            "kind": "main",
                            "name": f"慢速支撑登山步或原地抬膝走 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 45,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                        {
                            "kind": "recovery",
                            "name": f"原地轻松踏步调整呼吸 ({z2[0]}~{z2[1]} bpm)",
                            "duration_sec": 45,
                            "hr_zone": 2,
                            "hr_low": z2[0],
                            "hr_high": z2[1],
                        },
                    ],
                }
            ],
            cooldown=[{"name": "下肢与髋部静态拉伸放松", "duration_sec": cool_sec}],
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )

    # 4) 奇数日：居家空击拳击与核心有氧（Z2 上下肢协调有氧，避免枯燥）
    rounds = _calc_rounds(main_sec, 300, min_r=3, max_r=7)
    total_min = (warm_sec + rounds * 300 + cool_sec) // 60
    title = f"居家空击拳击与核心有氧 {total_min}min {_z_bpm_text('Z2', profile)}"
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.INDOOR_CARDIO,
        name=_format_name(day, title, adjusted=adjusted),
        target_hr_zone="Z2",
        duration_min=total_min,
        warmup=[{"name": "肩髋动态激活与轻节奏空击热身", "duration_sec": warm_sec}],
        main=[
            {
                "repeat": rounds,
                "steps": [
                    {
                        "kind": "main",
                        "name": f"站姿轻节奏直勾拳空击组合 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 120,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                    {
                        "kind": "main",
                        "name": f"原地高抬腿走与低冲击开合步 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 60,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                    {
                        "kind": "main",
                        "name": f"站姿斜腹提膝摆臂 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 60,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                    {
                        "kind": "recovery",
                        "name": f"原地踏步深呼吸过渡 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 60,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                ],
            }
        ],
        cooldown=[{"name": "肩背胸椎与下肢静态拉伸放松", "duration_sec": cool_sec}],
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )
