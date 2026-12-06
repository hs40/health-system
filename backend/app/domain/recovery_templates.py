"""三级分级恢复模板与非药物睡眠助眠包（纯常量、无 IO）。

依据 `[Rountree, 第2章]`、`[Kovacs]` 与 `[Hoffman]` 整理：
- REST（P1 强制休息）：零心血管负荷副交感恢复（仰卧束角式 + 靠墙抬腿 + 三腔延长呼气）。
- DOWNGRADE（P2 减量再生）：严格 <=35-40 min、Z2 封顶（<=55% HRmax 低冲）+ 8 部位避炎泡沫轴。
- SLEEP_NON_PHARM（睡差非药物减压包）：替代药物提醒，辅助副交感神经回落。
"""

from __future__ import annotations

from typing import Any

RECOVERY_TEMPLATES_BY_LEVEL: dict[str, dict[str, Any]] = {
    "REST": {
        "title": "P1 强制休息 · 副交感恢复模板",
        "max_duration_min": 20,
        "min_duration_min": 15,
        "max_hr_zone": "Z1",
        "cardiovascular_load": "zero",
        "steps": [
            {
                "name": "仰卧束角式（叠浴巾垫背、膝下垫枕放松髋内收肌）",
                "duration_sec": 600,
                "hr_zone": 1,
            },
            {
                "name": "靠墙抬腿式（促进下肢静脉回流与降心率）",
                "duration_sec": 300,
                "hr_zone": 1,
            },
            {
                "name": "三腔隔膜延长呼气（呼气时长 > 吸气，4-6 秒节奏）",
                "duration_sec": 300,
                "hr_zone": 1,
            },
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
            {
                "name": "低冲击散步 / 原地轻松踏步（<=55% HRmax 谈话自如）",
                "duration_sec": 1200,
                "hr_zone": 1,
            },
            {
                "name": (
                    "8 部位泡沫轴/网球避炎放松"
                    "（小腿/腘绳肌/髂胫束/臀肌/胸背；痛点停 10s 深呼吸，严禁碾压发炎肌腱）"
                ),
                "duration_sec": 600,
                "hr_zone": 1,
            },
            {
                "name": "AIS 主动分离式轻牵伸 + 腹式延长呼气",
                "duration_sec": 300,
                "hr_zone": 1,
            },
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
