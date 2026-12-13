"""三级分级恢复模板与非药物睡眠助眠包（纯常量、无 IO）。

依据 `[Rountree, 第2章]`、`[Kovacs]` 与 `[Hoffman]`：
- REST（P1 强制休息）：零心血管负荷副交感恢复；
- DOWNGRADE（P2 减量再生）：<=35-40 min、Z2 封顶（<=55% HRmax）+ 8 部位避炎泡沫轴；
- SLEEP_NON_PHARM（睡差非药物减压包）：辅助副交感神经回落。
"""

from __future__ import annotations

from typing import Any


def _step(name: str, duration_sec: int, hr_zone: int = 1) -> dict[str, Any]:
    return {"name": name, "duration_sec": duration_sec, "hr_zone": hr_zone}


RECOVERY_TEMPLATES_BY_LEVEL: dict[str, dict[str, Any]] = {
    "REST": {
        "title": "P1 强制休息 · 副交感恢复模板",
        "max_duration_min": 20,
        "min_duration_min": 15,
        "max_hr_zone": "Z1",
        "cardiovascular_load": "zero",
        "steps": [
            _step("仰卧束角式（叠浴巾垫背、膝下垫枕放松髋内收肌）", 600),
            _step("靠墙抬腿式（促进下肢静脉回流与降心率）", 300),
            _step("三腔隔膜延长呼气（呼气时长 > 吸气，4-6 秒节奏）", 300),
        ],
        "note": "今日禁止一切力量与耐力负荷；专注副交感神经修复、补水与早睡。",
    },
    "DOWNGRADE": {
        "title": "P2 减量再生 · 低冲击恢复 + 避炎泡沫轴",
        "max_duration_min": 35,
        "min_duration_min": 20,
        "max_hr_zone": "Z2",
        "preferred_hr_pct_max": 0.55,
        "steps": [
            _step("低冲击散步 / 原地轻松踏步（<=55% HRmax 谈话自如）", 1200),
            _step(
                "8 部位泡沫轴/网球避炎放松"
                "（小腿/腘绳肌/髂胫束/臀肌/胸背；痛点停 10s 深呼吸，严禁碾压发炎肌腱）",
                600,
            ),
            _step("AIS 主动分离式轻牵伸 + 腹式延长呼气", 300),
        ],
        "note": "严格封顶 Z2 / 35 min（超过 40 min 会反转为耐力消耗）；禁止间歇与连续力量。",
    },
    "SLEEP_NON_PHARM": {
        "title": "非药物睡眠修复与交感回落包",
        "steps": [
            "睡前 60 分钟调暗室内灯光并减少蓝光屏幕暴露",
            "12 分钟以上温水浴或颈肩部湿热敷促体温下降曲线",
            "隔膜式三腔延长呼气（吸 4s / 呼 6-8s）配合仰卧束角式 10-15 分钟",
            "若昨夜低血氧（SpO2 < 80%），优先侧卧睡姿并保持鼻腔/气道通畅",
        ],
    },
}
