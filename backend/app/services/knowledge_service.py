"""只读 FTS5（trigram）运动科学知识检索服务：确定性标签/编码优先 + 中文关键词兜底 + 零异常降级。"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("hs.services.knowledge")

_TITLE_PREFIX_RE = re.compile(r"(?:^|\s)(?:调整|变更|替换)[:：]\s*")
_DATE_TOKEN_RE = re.compile(r"\b\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?\b|\b\d{3,4}-")
_UNIT_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:min|分钟|km|公里|米|秒|s|h|小时|组|次)\b", re.I)
_SEP_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
_DOMAIN_ROOTS: tuple[str, ...] = (
    "足底筋膜炎", "冷水浴", "冷疗", "阈值跑", "间歇跑", "节奏跑", "恢复跑", "有氧跑",
    "轻松跑", "慢跑", "低冲", "居家", "高脚杯", "深蹲", "硬拉", "卧推", "引体", "平板",
    "力量", "拉伸", "活动度", "筋膜", "营养", "补水", "电解质", "钠盐", "糖原", "配速",
    "马拉松", "热习服", "高原", "副交感", "睡眠", "夜班", "Tempo", "HIIT", "CWI", "ACWR",
)


@dataclass(frozen=True, slots=True)
class KnowledgeSnippet:
    chunk_id: int
    title: str
    section_path: str
    domain_tags: list[str]
    codes: list[str]
    excerpt: str
    match_mode: str


def _to_snippet(
    row: tuple,
    match_mode: str,
    *,
    terms: Sequence[str] = (),
    max_chars: int = 360,
) -> KnowledgeSnippet:
    cid, title, sec, tags_str, codes_str, content = row
    text = str(content or "").strip()
    if len(text) <= max_chars:
        excerpt = text
    else:
        hit_pos = -1
        if terms:
            lower_text = text.lower()
            uniq_terms: list[str] = []
            seen_t: set[str] = set()
            cleaned = (str(x).strip() for x in terms if str(x).strip())
            for t in sorted(cleaned, key=len, reverse=True):
                tl = t.lower()
                if tl not in seen_t:
                    seen_t.add(tl)
                    uniq_terms.append(tl)
            for tl in uniq_terms:
                idx = lower_text.find(tl)
                if idx != -1:
                    hit_pos = idx
                    break
        if hit_pos >= 0:
            start = max(0, hit_pos - max_chars // 3)
            end = min(len(text), start + max_chars)
            start = max(0, end - max_chars)
            prefix = "..." if start > 0 else ""
            suffix = "..." if end < len(text) else ""
            excerpt = f"{prefix}{text[start:end]}{suffix}"
        else:
            excerpt = f"{text[:max_chars]}..."
    return KnowledgeSnippet(
        chunk_id=int(cid),
        title=str(title),
        section_path=str(sec),
        domain_tags=[t for t in str(tags_str or "").split() if t],
        codes=[c for c in str(codes_str or "").split() if c],
        excerpt=excerpt,
        match_mode=match_mode,
    )


def _extract_search_terms(query: str) -> tuple[list[str], list[str]]:
    """剥离日期/时长/状态前缀并拆出中英文核心词，避免整句引号 MATCH 归零。"""
    cleaned = _TITLE_PREFIX_RE.sub(" ", str(query or ""))
    cleaned = _DATE_TOKEN_RE.sub(" ", cleaned)
    cleaned = _UNIT_TOKEN_RE.sub(" ", cleaned)
    cleaned = _SEP_RE.sub(" ", cleaned).strip()

    trigram_terms: list[str] = []
    short_terms: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip()
        if len(t) < 2 or t.isdigit() or t.lower() in seen:
            return
        seen.add(t.lower())
        if len(t) >= 3:
            trigram_terms.append(t)
        else:
            short_terms.append(t)

    for chunk in cleaned.split():
        # 从无空格连续汉语中同步析出核心领域词根（如 居家低冲慢跑 -> 居家, 低冲, 慢跑）
        if len(chunk) >= 5 and re.search(r"[\u4e00-\u9fff]", chunk):
            for root in _DOMAIN_ROOTS:
                if root.lower() in chunk.lower():
                    _add(root)
        # 切分中英混合连续串（例如 Tempo阈值 -> Tempo, 阈值）
        for sub in re.findall(r"[A-Za-z][A-Za-z0-9_-]+|[\u4e00-\u9fff]{2,}", chunk):
            _add(sub)
        _add(chunk)

    return trigram_terms, short_terms


def _build_tag_clause(tag_filter: Sequence[str]) -> tuple[str, list[object]]:
    clean_tags = [str(t).strip().lower() for t in tag_filter if str(t).strip()]
    if not clean_tags:
        return "", []
    likes = " OR ".join("(' ' || lower(c.domain_tags) || ' ') LIKE ?" for _ in clean_tags)
    return f" AND ({likes})", [f"% {t} %" for t in clean_tags]


def _query_fts_hits(
    conn: sqlite3.Connection,
    trigram_terms: Sequence[str],
    *,
    tag_filter: Sequence[str] = (),
    row_limit: int = 6,
) -> list[tuple]:
    if not trigram_terms:
        return []
    tag_clause, params = _build_tag_clause(tag_filter)
    expr = " OR ".join('"' + t.replace('"', "") + '"' for t in trigram_terms[:6])
    sql = (
        "SELECT c.id, c.title, c.section_path, c.domain_tags, c.codes, c.content "
        "FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
        f"WHERE chunks_fts MATCH ?{tag_clause} "
        "ORDER BY bm25(chunks_fts) LIMIT ?"
    )
    return conn.execute(sql, [expr, *params, row_limit]).fetchall()


def _query_like_hits(
    conn: sqlite3.Connection,
    like_terms: Sequence[str],
    *,
    tag_filter: Sequence[str] = (),
    row_limit: int = 6,
) -> list[tuple]:
    if not like_terms:
        return []
    tag_clause, params = _build_tag_clause(tag_filter)
    conds = " OR ".join("(c.title LIKE ? OR c.content LIKE ?)" for _ in like_terms[:5])
    like_params: list[object] = []
    for t in like_terms[:5]:
        like_params.extend([f"%{t}%", f"%{t}%"])
    sql = (
        "SELECT c.id, c.title, c.section_path, c.domain_tags, c.codes, c.content "
        f"FROM chunks c WHERE ({conds}){tag_clause} LIMIT ?"
    )
    return conn.execute(sql, [*like_params, *params, row_limit]).fetchall()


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

    def _add_rows(
        rows: list[tuple],
        mode: str,
        *,
        terms: Sequence[str] = (),
    ) -> bool:
        for r in rows:
            cid = int(r[0])
            if cid not in seen_ids:
                seen_ids.add(cid)
                results.append(_to_snippet(r, mode, terms=terms))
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
            if _add_rows(rows, "exact_code", terms=(clean_c,)):
                return results

        # Step 2~4：query 非空时，tag FTS5 BM25 -> 全库 FTS5 BM25 -> 仅不足时才降级 LIKE
        q = str(query or "").strip()
        if q:
            trigram_terms, short_terms = _extract_search_terms(q)
            hit_terms = (q, *trigram_terms, *short_terms)
            if trigram_terms:
                if tags:
                    rows_scoped = _query_fts_hits(
                        conn, trigram_terms, tag_filter=tags, row_limit=cap * 2
                    )
                    if _add_rows(rows_scoped, "fts5_trigram", terms=hit_terms):
                        return results
                rows_all = _query_fts_hits(conn, trigram_terms, row_limit=cap * 2)
                if _add_rows(rows_all, "fts5_trigram", terms=hit_terms):
                    return results

            like_terms = short_terms or trigram_terms or [q]
            if tags:
                like_scoped = _query_like_hits(
                    conn, like_terms, tag_filter=tags, row_limit=cap * 2
                )
                if _add_rows(like_scoped, "like_fallback", terms=hit_terms):
                    return results
            like_all = _query_like_hits(conn, like_terms, row_limit=cap * 2)
            if _add_rows(like_all, "like_fallback", terms=hit_terms):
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
