"""只读 FTS5（trigram）运动科学知识检索服务：确定性标签/编码优先 + 中文关键词兜底 + 零异常降级。"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("hs.services.knowledge")


@dataclass(frozen=True, slots=True)
class KnowledgeSnippet:
    chunk_id: int
    title: str
    section_path: str
    domain_tags: list[str]
    codes: list[str]
    excerpt: str
    match_mode: str


def _to_snippet(row: tuple, match_mode: str, max_chars: int = 360) -> KnowledgeSnippet:
    cid, title, sec, tags_str, codes_str, content = row
    text = str(content or "").strip()
    excerpt = f"{text[:max_chars]}..." if len(text) > max_chars else text
    return KnowledgeSnippet(
        chunk_id=int(cid),
        title=str(title),
        section_path=str(sec),
        domain_tags=[t for t in str(tags_str or "").split() if t],
        codes=[c for c in str(codes_str or "").split() if c],
        excerpt=excerpt,
        match_mode=match_mode,
    )


def search_knowledge(
    db_path: Path,
    *,
    query: str = "",
    tags: Sequence[str] = (),
    codes: Sequence[str] = (),
    limit: int = 3,
) -> list[KnowledgeSnippet]:
    """先确定性精确匹配 ``codes`` / ``tags``，再以 FTS5 trigram BM25 兜底。

    若 ``db_path`` 不存在或查询出错，记录日志并优雅返回 ``[]``（绝不中断日任务）。
    """
    if not db_path or not db_path.is_file():
        return []

    cap = max(1, min(10, int(limit)))
    results: list[KnowledgeSnippet] = []
    seen_ids: set[int] = set()

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("无法打开知识库 FTS 索引 %s，降级为空: %s", db_path, exc)
        return []

    try:
        # 1) 确定性编码精确匹配（SQ_01 / A01 / CR-09 等）
        for code in codes:
            clean_c = str(code).strip()
            if not clean_c:
                continue
            rows = conn.execute(
                "SELECT id, title, section_path, domain_tags, codes, content FROM chunks "
                "WHERE (' ' || codes || ' ') LIKE ? LIMIT ?",
                (f"% {clean_c} %", cap),
            ).fetchall()
            for r in rows:
                if r[0] not in seen_ids:
                    seen_ids.add(int(r[0]))
                    results.append(_to_snippet(r, "exact_code"))
                    if len(results) >= cap:
                        return results

        # 2) 确定性主题标签匹配
        for tag in tags:
            clean_t = str(tag).strip().lower()
            if not clean_t:
                continue
            rows = conn.execute(
                "SELECT id, title, section_path, domain_tags, codes, content FROM chunks "
                "WHERE (' ' || lower(domain_tags) || ' ') LIKE ? LIMIT ?",
                (f"% {clean_t} %", cap),
            ).fetchall()
            for r in rows:
                if r[0] not in seen_ids:
                    seen_ids.add(int(r[0]))
                    results.append(_to_snippet(r, "exact_tag"))
                    if len(results) >= cap:
                        return results

        # 3) FTS5 trigram BM25（len>=3）或 LIKE（短词 1-2 字）
        q = str(query or "").strip()
        if q:
            if len(q) >= 3:
                # 拆为安全的引号短语以兼容中英文混合字符与连字符
                safe_q = '"' + q.replace('"', "") + '"'
                rows = conn.execute(
                    "SELECT c.id, c.title, c.section_path, c.domain_tags, c.codes, c.content "
                    "FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                    "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT ?",
                    (safe_q, cap * 2),
                ).fetchall()
                mode = "fts5_trigram"
            else:
                rows = conn.execute(
                    "SELECT id, title, section_path, domain_tags, codes, content FROM chunks "
                    "WHERE title LIKE ? OR content LIKE ? LIMIT ?",
                    (f"%{q}%", f"%{q}%", cap * 2),
                ).fetchall()
                mode = "like_fallback"

            for r in rows:
                if r[0] not in seen_ids:
                    seen_ids.add(int(r[0]))
                    results.append(_to_snippet(r, mode))
                    if len(results) >= cap:
                        return results
    except Exception as exc:  # noqa: BLE001
        logger.warning("知识库检索失败 %s，降级返回已有结果: %s", db_path, exc)
    finally:
        conn.close()

    return results


__all__ = ["KnowledgeSnippet", "search_knowledge"]
