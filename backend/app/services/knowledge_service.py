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


def _query_text_hits(
    conn: sqlite3.Connection,
    query: str,
    *,
    tag_filter: Sequence[str] = (),
    row_limit: int = 6,
) -> tuple[list[tuple], str]:
    clean_tags = [str(t).strip().lower() for t in tag_filter if str(t).strip()]
    tag_clause = ""
    params: list[object] = []
    if clean_tags:
        likes = " OR ".join("(' ' || lower(c.domain_tags) || ' ') LIKE ?" for _ in clean_tags)
        tag_clause = f" AND ({likes})"
        params.extend(f"% {t} %" for t in clean_tags)

    if len(query) >= 3:
        safe_q = '"' + query.replace('"', "") + '"'
        sql = (
            "SELECT c.id, c.title, c.section_path, c.domain_tags, c.codes, c.content "
            "FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
            f"WHERE chunks_fts MATCH ?{tag_clause} "
            "ORDER BY bm25(chunks_fts) LIMIT ?"
        )
        rows = conn.execute(sql, [safe_q, *params, row_limit]).fetchall()
        return rows, "fts5_trigram"

    sql = (
        "SELECT c.id, c.title, c.section_path, c.domain_tags, c.codes, c.content "
        "FROM chunks c WHERE (c.title LIKE ? OR c.content LIKE ?)"
        f"{tag_clause} LIMIT ?"
    )
    rows = conn.execute(sql, [f"%{query}%", f"%{query}%", *params, row_limit]).fetchall()
    return rows, "like_fallback"


def search_knowledge(
    db_path: Path,
    *,
    query: str = "",
    tags: Sequence[str] = (),
    codes: Sequence[str] = (),
    limit: int = 3,
) -> list[KnowledgeSnippet]:
    """三段融合检索：Step 1 编码精确匹配 -> Step 2 FTS5 BM25 -> Step 3 标签轮询兜底。

    若 ``db_path`` 不存在或查询出错，记录日志并优雅返回 ``[]``（绝不中断日任务）。
    """
    if not db_path or not db_path.is_file():
        return []

    cap = max(1, min(10, int(limit)))
    results: list[KnowledgeSnippet] = []
    seen_ids: set[int] = set()

    def _add_rows(rows: list[tuple], mode: str) -> bool:
        for r in rows:
            cid = int(r[0])
            if cid not in seen_ids:
                seen_ids.add(cid)
                results.append(_to_snippet(r, mode))
                if len(results) >= cap:
                    return True
        return False

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("无法打开知识库 FTS 索引 %s，降级为空: %s", db_path, exc)
        return []

    try:
        # Step 1：确定性编码精确匹配（SQ_01 / A01 / CR-09 等）
        for code in codes:
            clean_c = str(code).strip()
            if not clean_c:
                continue
            rows = conn.execute(
                "SELECT id, title, section_path, domain_tags, codes, content FROM chunks "
                "WHERE (' ' || codes || ' ') LIKE ? LIMIT ?",
                (f"% {clean_c} %", cap),
            ).fetchall()
            if _add_rows(rows, "exact_code"):
                return results

        # Step 2：只要 query 非空，必须先执行 FTS5 trigram BM25（先标签子集、不足再全库补齐）
        q = str(query or "").strip()
        if q:
            if tags:
                rows_scoped, mode = _query_text_hits(conn, q, tag_filter=tags, row_limit=cap * 2)
                if _add_rows(rows_scoped, mode):
                    return results
            rows_all, mode_all = _query_text_hits(conn, q, row_limit=cap * 2)
            if _add_rows(rows_all, mode_all):
                return results

        # Step 3：仅当 query 为空或 Step 1+2 仍不足时，按 tags 轮询兜底（防首标签垄断）
        per_tag_rows: list[list[tuple]] = []
        for tag in tags:
            clean_t = str(tag).strip().lower()
            if not clean_t:
                continue
            rows = conn.execute(
                "SELECT id, title, section_path, domain_tags, codes, content FROM chunks "
                "WHERE (' ' || lower(domain_tags) || ' ') LIKE ? LIMIT ?",
                (f"% {clean_t} %", cap),
            ).fetchall()
            if rows:
                per_tag_rows.append(rows)

        for idx in range(cap):
            progressed = False
            for rows in per_tag_rows:
                if idx < len(rows):
                    progressed = True
                    if _add_rows([rows[idx]], "exact_tag"):
                        return results
            if not progressed:
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("知识库检索失败 %s，降级返回已有结果: %s", db_path, exc)
    finally:
        conn.close()

    return results


__all__ = ["KnowledgeSnippet", "search_knowledge"]
