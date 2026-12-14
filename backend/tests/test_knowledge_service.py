"""SQLite FTS5 (tokenize='trigram') 知识库建库与中文/编码/标签检索测试。"""

from __future__ import annotations

from pathlib import Path

from app.services.knowledge_service import search_knowledge
from scripts.build_knowledge_index import build_fts_index

_SAMPLE_MANUAL = """# 专项训练知识切片测试集

## 力量常见错误与处理

### SQ_01 深度不足与髋膝轨迹
执行深蹲时确保髋折痕低于髌骨上缘。禁止半蹲与早安式代偿。

## 伤病恢复与拉伸路由

### 足底筋膜炎（Plantar Fasciitis）72h 后处理
足底筋膜炎急性期 <72 小时严禁拉伸；72h 亚急性期后可启用 J03 / J06 / L05 静态拉伸。

## 恢复冷疗红线

### CR-09 力量训练后冷水浴禁忌
力量或增肌抗阻训练后 5 分钟至 4 小时内严禁冷水浴（CWI），防止钝化 mTOR 合成适应。
"""


def test_build_and_search_fts5_trigram_chinese_and_codes(tmp_path: Path) -> None:
    md_path = tmp_path / "manual_fixture.md"
    md_path.write_text(_SAMPLE_MANUAL, encoding="utf-8")
    db_path = tmp_path / "sports_science.fts.db"

    n_chunks = build_fts_index(md_path, db_path)
    assert n_chunks >= 3

    # 1. 纯中文关键词 trigram 精准召回（"足底筋膜炎" / "冷水浴"）
    pf_hits = search_knowledge(db_path, query="足底筋膜炎")
    assert pf_hits and any("足底筋膜炎" in (h.title + h.excerpt) for h in pf_hits)
    assert pf_hits[0].match_mode == "fts5_trigram"

    cwi_hits = search_knowledge(db_path, query="冷水浴")
    assert cwi_hits and any("CR-09" in h.codes for h in cwi_hits)

    # 2. 确定性编码与标签优先召回
    code_hits = search_knowledge(db_path, codes=("SQ_01",))
    assert code_hits and code_hits[0].match_mode == "exact_code"

    tag_hits = search_knowledge(db_path, tags=("mobility",), limit=2)
    assert tag_hits and tag_hits[0].match_mode == "exact_tag"

    # 3. 索引缺失时优雅降级返回空列表（绝不抛异常）
    assert search_knowledge(tmp_path / "missing.fts.db", query="冷水浴") == []


def test_search_knowledge_tags_plus_query_never_starves_fts5(tmp_path: Path) -> None:
    """回归：先灌入 10 条宽标签 recovery 记录，末尾插入目标词，联合查询 FTS5 仍排第 1。"""
    decoy = "\n\n".join(
        f"## 常规恢复策略 {i}\n保持规律睡眠与温和低强恢复散步，持续监测 HRV 基线波动。"
        for i in range(1, 11)
    )
    md = decoy + "\n\n" + _SAMPLE_MANUAL
    md_path = tmp_path / "dense_recovery_manual.md"
    md_path.write_text(md, encoding="utf-8")
    db_path = tmp_path / "dense.fts.db"
    build_fts_index(md_path, db_path)

    pf = search_knowledge(
        db_path, query="足底筋膜炎", tags=("recovery", "running", "nutrition"), limit=3
    )
    assert len(pf) == 3
    assert pf[0].match_mode == "fts5_trigram"
    assert "足底筋膜炎" in (pf[0].title + pf[0].excerpt)

    cwi = search_knowledge(
        db_path, query="冷水浴", tags=("recovery", "running", "nutrition"), limit=3
    )
    assert len(cwi) == 3
    assert cwi[0].match_mode == "fts5_trigram"
    assert "CR-09" in cwi[0].codes


def test_search_knowledge_workout_titles_extract_keywords_without_zero_hit(
    tmp_path: Path,
) -> None:
    """回归：带冒号/修饰语/时长单位的课表标题不再整句引号 MATCH 归零。"""
    manual = (
        _SAMPLE_MANUAL
        + "\n\n## 跑步流派与配速指南\n\n"
        + "### Tempo 阈值跑训练准则\n"
        + "阈值跑（T 配速 / Tempo）周量不超过周跑量的 10% 且单次连续不超过 20 分钟。\n\n"
        + "### 居家低冲慢跑与减脂替代\n"
        + "寒冷或无器械环境下采用低冲慢跑原地有氧，心率维持 Z2 并注意热身。\n"
    )
    md_path = tmp_path / "workout_title_manual.md"
    md_path.write_text(manual, encoding="utf-8")
    db_path = tmp_path / "workout_titles.fts.db"
    build_fts_index(md_path, db_path)

    tempo_hits = search_knowledge(
        db_path,
        query="调整：Tempo 阈值跑 45min",
        tags=("recovery", "running", "nutrition"),
        limit=3,
    )
    assert tempo_hits and tempo_hits[0].match_mode == "fts5_trigram"
    assert "Tempo" in (tempo_hits[0].title + tempo_hits[0].excerpt)

    indoor_hits = search_knowledge(
        db_path,
        query="居家低冲慢跑 40min",
        tags=("recovery", "running", "nutrition"),
        limit=3,
    )
    assert indoor_hits and indoor_hits[0].match_mode in ("fts5_trigram", "like_fallback")
    assert "低冲慢跑" in (indoor_hits[0].title + indoor_hits[0].excerpt)
