"""SQLite FTS5 (tokenize='trigram') 知识库建库与中文/编码/标签检索测试。"""

from __future__ import annotations

from pathlib import Path

from app.services.knowledge_service import search_knowledge
from scripts.build_knowledge_index import build_fts_index, split_markdown_chunks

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


def test_split_markdown_chunks_h4_and_long_section_subchunks() -> None:
    """四级标题可独立切分，>900 字符大节按空行拆为子块并保留上级标题前缀。"""
    p1 = "有氧耐力基础阶段强调低心率有氧累积与跑姿经济性，" + ("稳步推进跑量与呼吸节律。" * 35)
    p2 = "进入专项期后引入阈值巡航与马拉松配速段，严守 CR-08 双轨平衡。" + ("监控 28 天负荷。" * 35)
    p3 = "赛前减量阶段保持强度并削减总跑量，注意补液与糖原补充。" + ("保证高质量夜间恢复。" * 35)
    md = (
        f"### 第三章 长跑周期化方案\n\n{p1}\n\n{p2}\n\n{p3}\n\n"
        "#### 3.1 四级子节标题\n\n短段落说明。\n"
    )

    chunks = split_markdown_chunks(md, max_chunk_chars=900)
    assert len(chunks) >= 3
    long_subchunks = [c for c in chunks if c["title"] == "第三章 长跑周期化方案"]
    assert len(long_subchunks) >= 2
    assert all(c["content"].startswith("【第三章 长跑周期化方案】\n") for c in long_subchunks)
    assert any("CR-08" in c["codes"] for c in long_subchunks)
    h4_chunks = [c for c in chunks if c["title"] == "3.1 四级子节标题"]
    assert len(h4_chunks) == 1
    assert "第三章 长跑周期化方案 > 3.1 四级子节标题" in h4_chunks[0]["section_path"]


def test_search_knowledge_contextual_snippet_window_for_late_match(tmp_path: Path) -> None:
    """长文本后半段命中目标词时，_to_snippet 围绕命中词居中截窗而非盲切开头 360 字。"""
    filler = "基础有氧恢复训练需保持规律作息与温和步频控制，做好动态热身与足踝稳定。" * 18
    late_body = (
        f"{filler}"
        "针对足底筋膜炎亚急性期恢复，72h 后可使用网球滚压足底并配合 J03/L05 轻量拉伸，"
        "同时暂停高冲击折返跳直至晨起第一步痛感显著消退。"
    )
    assert 650 < len(late_body) <= 880
    md_path = tmp_path / "late_match_manual.md"
    md_path.write_text(f"#### 下肢伤病专题\n\n{late_body}\n", encoding="utf-8")
    db_path = tmp_path / "late_match.fts.db"
    build_fts_index(md_path, db_path)

    hits = search_knowledge(db_path, query="足底筋膜炎", limit=1)
    assert len(hits) == 1
    assert hits[0].match_mode == "fts5_trigram"
    assert "足底筋膜炎" in hits[0].excerpt
    assert hits[0].excerpt.startswith("...")
    assert len(hits[0].excerpt) <= 366


def test_search_knowledge_full_corpus_fts5_beats_scoped_like_fallback(tmp_path: Path) -> None:
    """全库 FTS5 BM25 精准命中必须排在 tag 子集 2 字词 root LIKE 兜底之前。"""
    decoys = "\n\n".join(
        f"## 恢复肌筋膜放松指南 {i}\n通过规律睡眠与温和肌筋膜滚动促进夜间 HRV 恢复。"
        for i in range(1, 5)
    )
    target = (
        "## 四肢物理拉伸与关节活动度\n\n"
        "### 17 足底痛与足底筋膜炎（Plantar Fasciitis）处方\n"
        "Plantar Surface Smash 足底踩球松解每侧 2 分钟 + Forefoot Mobilization 前足松解。"
    )
    md_path = tmp_path / "full_corpus_fts_priority.md"
    md_path.write_text(f"{decoys}\n\n{target}\n", encoding="utf-8")
    db_path = tmp_path / "full_corpus_fts_priority.fts.db"
    build_fts_index(md_path, db_path)

    hits = search_knowledge(
        db_path,
        query="足底筋膜炎",
        tags=("recovery", "running", "nutrition"),
        limit=3,
    )
    assert len(hits) >= 1
    assert hits[0].match_mode == "fts5_trigram"
    assert "足底筋膜炎" in (hits[0].title + hits[0].excerpt)
