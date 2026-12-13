"""无器械恶劣天气室内有氧训练库（纯计算、无 IO，兼容 Garmin Venu 3 推送）。

家中无动感单车/椭圆机/跑步机/划船机/骑行台；
所有课表使用 ``Sport.INDOOR_CARDIO`` 与 RAMP 热身/静态冷身。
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
    "动感单车", "单车", "椭圆机", "跑步机", "划船机", "骑行台", "骑行",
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
        if isinstance(step.get("steps"), list):
            names.extend(_iter_step_names(step["steps"]))
    return names


def has_forbidden_cardio_equipment(session: TrainingSession) -> list[str]:
    """检查课表名称与步骤中是否出现家中不存在的有氧器械名称。"""
    combined = " ".join(
        t for t in [
            session.name,
            *_iter_step_names(session.warmup),
            *_iter_step_names(session.main),
            *_iter_step_names(session.cooldown),
        ]
        if t
    )
    return [kw for kw in FORBIDDEN_CARDIO_EQUIPMENT if kw in combined]


def format_session_name(day: dt.date, title: str, *, adjusted: bool) -> str:
    prefix = day.strftime("%m%d")
    body = f"{prefix}-{title}" if not title.startswith(prefix) else title
    return apply_adjustment_name("", body) if adjusted else body


def z_bpm_text(zone: str, profile: TrainingProfile) -> str:
    bounds = zone_bounds(zone, profile)
    return f"@{bounds[0]}~{bounds[1]}" if bounds else f"@{zone}"


_format_name = format_session_name
_z_bpm_text = z_bpm_text


def _calc_rounds(main_sec: int, round_sec: int, *, min_r: int = 3, max_r: int = 10) -> int:
    return max(min_r, min(max_r, int(round(main_sec / round_sec))))


def _hr_step(
    name: str,
    duration_sec: int,
    hr_zone: int,
    hr_low: int,
    hr_high: int,
    *,
    kind: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "duration_sec": duration_sec,
        "hr_zone": hr_zone,
        "hr_low": hr_low,
        "hr_high": hr_high,
    }
    if kind is not None:
        out["kind"] = kind
    return out


def _cue_step(
    name: str,
    duration_sec: int,
    *,
    pct_mas: float | None = None,
    pace_low: float | None = None,
    pace_high: float | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """<90s 或 >100% MAS 短间歇/恢复步骤：禁用 HR 控强，改用速度/%MAS/体感提示。"""
    out: dict[str, Any] = {"name": name, "duration_sec": duration_sec}
    if pct_mas is not None:
        out["pct_mas"] = float(pct_mas)
    if pace_low is not None and pace_high is not None:
        out["pace_low"], out["pace_high"] = float(pace_low), float(pace_high)
    if kind is not None:
        out["kind"] = kind
    return out


def _mk_cardio(
    day: dt.date,
    title: str,
    target_hr_zone: str,
    duration_min: int,
    warm_sec: int,
    cool_sec: int,
    main: list[dict[str, Any]],
    profile: TrainingProfile,
    *,
    adjusted: bool,
) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.INDOOR_CARDIO,
        name=format_session_name(day, title, adjusted=adjusted),
        target_hr_zone=target_hr_zone,
        duration_min=duration_min,
        warmup=build_ramp_warmup("indoor_cardio", profile=profile, total_sec=warm_sec),
        main=main,
        cooldown=build_static_cooldown("indoor_cardio", total_sec=cool_sec),
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )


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
    z4 = zone_bounds("Z4", profile) or (154, 167)
    dur = max(20, min(profile.session_max_minutes, int(duration_min)))

    if easy_only or dur <= 35:
        capped = min(35, dur)
        main_sec = max(600, capped * 60 - 540)
        p1 = int(round(main_sec * 0.6))
        p2 = max(180, main_sec - p1)
        rng = f"{z1[0]}~{z2[1]} bpm"
        return _mk_cardio(
            day, f"居家低冲再生走步与呼吸灵活性 {capped}min {z_bpm_text('Z1', profile)}",
            "Z2", capped, 240, 300, [
                _hr_step(f"原地低冲快走摆臂（<=55% HRmax 谈话自如 {rng}）", p1, 2, z1[0], z2[1]),
                _hr_step(f"侧步踏步与温和抬膝（零跳跃 {rng}）", p2, 2, z1[0], z2[1]),
            ], profile, adjusted=adjusted,
        )

    if target_zone in ("Z4", "Z5") or mode_hint == "hiit_esd":
        main_sec = max(900, dur * 60 - 720)
        rounds = _calc_rounds(main_sec, 270, min_r=4, max_r=6)
        total_min = min(profile.session_max_minutes, max(dur, (720 + rounds * 270) // 60))
        return _mk_cardio(
            day, f"居家无器械ESD高功率心肺间歇 {total_min}min {z_bpm_text('Z4', profile)}",
            "Z4", total_min, 360, 360, [{
                "repeat": rounds,
                "steps": [
                    _hr_step(
                        f"快频高抬腿/去俯卧撑半波比/登山跑或楼道快步上爬 ({z4[0]}~{z4[1]} bpm)",
                        150, 4, z4[0], z4[1], kind="interval",
                    ),
                    _hr_step(
                        f"原地步行调整（若爬楼请乘梯或慢扶下 {z2[0]}~{z2[1]} bpm）",
                        120, 2, z2[0], z2[1], kind="recovery",
                    ),
                ],
            }], profile, adjusted=adjusted,
        )

    main_sec = max(900, dur * 60 - 660)
    if target_zone == "Z3" or mode_hint == "fartlek_esd":
        rounds = _calc_rounds(main_sec, 180, min_r=6, max_r=10)
        total_min = min(profile.session_max_minutes, (660 + rounds * 180) // 60)
        return _mk_cardio(
            day, f"居家ESD动态变奏循环 {total_min}min {z_bpm_text('Z3', profile)}",
            "Z3", total_min, 300, 360, [{
                "repeat": rounds,
                "steps": [
                    _cue_step(
                        "轻快开合跳/高抬腿40s+快踏步20s（~105% MAS / 体感节奏，无心率强控）",
                        60, pct_mas=105.0, kind="interval",
                    ),
                    _hr_step(
                        f"低冲原地慢踏步调整 ({z2[0]}~{z2[1]} bpm)",
                        120, 2, z2[0], z2[1], kind="recovery",
                    ),
                ],
            }], profile, adjusted=adjusted,
        )

    if dur >= 48 or mode_hint == "long_indoor":
        b1 = max(360, main_sec // 3)
        b2 = min(1200, b1)
        b3 = max(300, main_sec - b1 - b2)
        z2_rng = f"({z2[0]}~{z2[1]} bpm)"
        return _mk_cardio(
            day, f"居家多模块低冲击长时有氧 {dur}min {z_bpm_text('Z2', profile)}",
            "Z2", dur, 300, 360, [
                _hr_step(f"模块1：快步原地踏步出拳 {z2_rng}", b1, 2, z2[0], z2[1]),
                _hr_step(f"模块2：节拍轻跳绳与侧滑步交替 {z2_rng}", b2, 2, z2[0], z2[1]),
                _hr_step(f"模块3：动态核心流动性与原地小步慢跑 {z2_rng}", b3, 2, z2[0], z2[1]),
            ], profile, adjusted=adjusted,
        )

    rounds = _calc_rounds(main_sec, 360, min_r=3, max_r=6)
    total_min = min(profile.session_max_minutes, (660 + rounds * 360) // 60)
    return _mk_cardio(
        day, f"居家低冲慢跑与节拍轻跳绳底座 {total_min}min {z_bpm_text('Z2', profile)}",
        "Z2", total_min, 300, 360, [{
            "repeat": rounds,
            "steps": [
                _hr_step(
                    f"节拍轻跳绳或双足高频摆臂踏步 ({z2[0]}~{z2[1]} bpm)",
                    180, 2, z2[0], z2[1], kind="main",
                ),
                _hr_step(
                    f"原地小步慢跑与宽蹲侧移 ({z2[0]}~{z2[1]} bpm)",
                    120, 2, z2[0], z2[1], kind="main",
                ),
                _cue_step(
                    "原地轻松步行调整呼吸（60s 体感自然回落）",
                    60, kind="recovery",
                ),
            ],
        }], profile, adjusted=adjusted,
    )
