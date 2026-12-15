"""离线构建《专业运动训练知识与实战方案手册》SQLite FTS5 只读知识底座（tokenize='trigram'）。

严禁将手册原文或私有路径硬编码进仓库；仅通过 CLI ``--source`` 读取本地文件写入被忽略库。
用法：
  cd backend
  .venv/Scripts/python.exe -m scripts.build_knowledge_index --source <手册.md>
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import get_settings  # noqa: E402

_TAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "running": ("跑步", "马拉松", "vdot", "daniels", "hansons", "pfitzinger", "坡度", "配速"),
    "strength": ("力量", "杠铃", "深蹲", "卧推", "硬拉", "囚徒", "yayog", "contreras", "vbt"),
    "hiit": ("hiit", "间歇", "mas", "30-15", "ift", "划船", "功率车", "泳池", "css"),
    "mobility": ("拉伸", "活动度", "松解", "筋膜", "starrett", "walker", "beighton", "夹挤"),
    "recovery": ("恢复", "冷水浴", "cwi", "睡眠", "hrv", "饱和", "急性", "72h"),
    "nutrition": ("营养", "蛋白", "碳水", "补液", "电解质", "钠", "糖原"),
    "errata": ("勘误", "修正", "errata"),
    "cues": ("口令", "cue", "执教", "错误码", "动作示范"),
}

_CODE_RE = re.compile(
    r"\b(?:SQ_0[1-5]|BP_0[1-4]|DL_0[1-4]|OHP_0[1-3]|PC_0[12]|AS_01|"
    r"[A-L](?:0[1-9]|[1-3][0-9])|"
    r"(?:CR|GR)-0[1-9]|(?:CR|GR)-10|"
    r"R-(?:0[1-9]|1[0-7]))\b"
)


def extract_tags_and_codes(title: str, body: str) -> tuple[list[str], list[str]]:
    text = f"{title}\n{body}".lower()
    tags = [
        tag for tag, kws in _TAG_KEYWORDS.items() if any(kw in text for kw in kws)
    ]
    codes = sorted(set(_CODE_RE.findall(f"{title}\n{body}")))
    return tags or ["general"], codes


def _split_large_content(content: str, max_chars: int = 900) -> list[str]:
    """将超长章节按空行段落拆为 <= max_chars 的子块（单段超长时再按行/句拆分）。"""
    if len(content) <= max_chars:
        return [content]

    units: list[str] = []
    for para in re.split(r"\n\s*\n+", content):
        p = para.strip()
        if not p:
            continue
        if len(p) <= max_chars:
            units.append(p)
            continue
        for ln in p.splitlines():
            s = ln.strip()
            if not s:
                continue
            if len(s) <= max_chars:
                units.append(s)
            else:
                for seg in re.split(r"(?<=[。！？；.!?;])\s*", s):
                    seg = seg.strip()
                    if not seg:
                        continue
                    for i in range(0, len(seg), max_chars):
                        units.append(seg[i : i + max_chars])

    subchunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for u in units:
        sep = 2 if cur else 0
        if cur and cur_len + sep + len(u) > max_chars:
            subchunks.append("\n\n".join(cur))
            cur = [u]
            cur_len = len(u)
        else:
            cur.append(u)
            cur_len += sep + len(u)
    if cur:
        subchunks.append("\n\n".join(cur))
    return subchunks or [content]


def split_markdown_chunks(
    markdown_text: str,
    max_chunk_chars: int = 900,
) -> list[dict[str, str]]:
    """按 Markdown 标题（# / ## / ### / ####）及段落阈值切分为结构化 FTS 片段。"""
    chunks: list[dict[str, str]] = []
    h_stack: dict[int, str] = {}
    cur_title = "概览"
    buf: list[str] = []

    def _flush() -> None:
        content = "\n".join(buf).strip()
        if not content:
            return
        sec_path = " > ".join(h_stack[k] for k in sorted(h_stack)) or cur_title
        subchunks = _split_large_content(content, max_chars=max_chunk_chars)
        multi = len(subchunks) > 1
        for sub in subchunks:
            sub_content = f"【{cur_title}】\n{sub}" if multi else sub
            tags, codes = extract_tags_and_codes(cur_title, sub_content)
            chunks.append(
                {
                    "title": cur_title,
                    "section_path": sec_path,
                    "domain_tags": " ".join(tags),
                    "codes": " ".join(codes),
                    "content": sub_content,
                }
            )

    for line in markdown_text.splitlines():
        m = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        if m:
            _flush()
            buf.clear()
            lvl = len(m.group(1))
            heading = m.group(2).strip()
            h_stack = {k: v for k, v in h_stack.items() if k < lvl}
            h_stack[lvl] = heading
            cur_title = heading
        else:
            buf.append(line)
    _flush()
    return chunks


def build_fts_index(source_md: Path, output_db: Path) -> int:
    """读取本地 Markdown 切分并原子构建 SQLite FTS5 (`tokenize='trigram'`) 索引库。"""
    raw = source_md.read_text(encoding="utf-8")
    chunks = split_markdown_chunks(raw)
    output_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = output_db.with_name(f"{output_db.name}.tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    conn = sqlite3.connect(str(tmp_db))
    try:
        conn.executescript(
            """
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                section_path TEXT NOT NULL,
                domain_tags TEXT NOT NULL,
                codes TEXT NOT NULL,
                content TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                title,
                section_path,
                domain_tags,
                codes,
                content,
                content='chunks',
                content_rowid='id',
                tokenize='trigram'
            );
            """
        )
        conn.executemany(
            "INSERT INTO chunks (title, section_path, domain_tags, codes, content) "
            "VALUES (:title, :section_path, :domain_tags, :codes, :content)",
            chunks,
        )
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        conn.commit()
    except Exception:
        conn.close()
        tmp_db.unlink(missing_ok=True)
        raise
    else:
        conn.close()
    os.replace(tmp_db, output_db)
    return len(chunks)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build SQLite FTS5 trigram sports science index")
    ap.add_argument("--source", type=Path, required=True, help="本地运动科学手册 Markdown 路径")
    ap.add_argument(
        "--output",
        type=Path,
        default=get_settings().knowledge_db_path,
        help="输出只读 FTS5 SQLite 路径（默认读取 Settings.knowledge_db_path）",
    )
    args = ap.parse_args(argv)
    if not args.source.is_file():
        print(f"Source file not found: {args.source}", file=sys.stderr)
        return 2
    n = build_fts_index(args.source, args.output)
    print(f"Built FTS5 trigram index: chunks={n}, output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
