"""Feishu Agent 的“新知道的东西”存储：查证过的公开事实摘要。

和业务文章表 articles 分开：articles 是待审核的行业文章稿源；
agent_knowledge 是 Agent 查网后记下的简短知识，方便再次回答。
所有写入必须带上来源（最好有公开 URL），不能代替人工审核。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app import markdown

MAX_TITLE = 300
MAX_CONTENT = 8000
MAX_SOURCE = 200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clip(text: str, limit: int) -> str:
    value = str(text or "").strip()
    return value[:limit]


def add_knowledge(
    conn,
    title: str,
    content: str,
    source_name: str = "",
    source_url: str = "",
) -> int:
    """新增或更新一条 Agent 知识；同一来源 URL 或同一标题会更新原记录。"""
    title = _clip(title, MAX_TITLE)
    content = _clip(content, MAX_CONTENT)
    source_name = _clip(source_name, MAX_SOURCE)
    source_url = _clip(source_url, 1000)
    if not title or not content:
        raise ValueError("title 和 content 不能为空")
    normalized_url = markdown.normalize_url(source_url) if source_url else ""
    if normalized_url and not normalized_url.startswith(("http://", "https://")):
        normalized_url = ""

    existing = None
    if normalized_url:
        existing = conn.execute(
            "SELECT id FROM agent_knowledge WHERE source_url = ? ORDER BY id LIMIT 1",
            (normalized_url,),
        ).fetchone()
    if existing is None and not normalized_url:
        existing = conn.execute(
            "SELECT id FROM agent_knowledge WHERE title = ? AND source_url IS NULL ORDER BY id LIMIT 1",
            (title,),
        ).fetchone()

    now = _now()
    if existing is not None:
        conn.execute(
            """
            UPDATE agent_knowledge
            SET title = ?, content = ?, source_name = ?, source_url = ?, updated_at = ?
            WHERE id = ?
            """,
            (title, content, source_name, normalized_url or None, now, existing["id"]),
        )
        conn.commit()
        return int(existing["id"])

    cur = conn.execute(
        """
        INSERT INTO agent_knowledge
            (title, content, source_name, source_url, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (title, content, source_name, normalized_url or None, now, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def _terms(query: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]+", query or "")
    return [token for token in tokens if token.strip()][:6]


def search_knowledge(conn, query: str, limit: int = 5) -> list[dict]:
    limit = max(1, min(int(limit), 20))
    terms = _terms(query)
    if not terms:
        rows = conn.execute(
            "SELECT * FROM agent_knowledge ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        where = " OR ".join(
            ["title LIKE ? OR content LIKE ? OR source_name LIKE ?" for _ in terms]
        )
        params: list[str] = []
        for term in terms:
            like = f"%{term}%"
            params.extend([like, like, like])
        rows = conn.execute(
            f"SELECT * FROM agent_knowledge WHERE {where} "
            "ORDER BY updated_at DESC, id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["content"] = (item.get("content") or "")[:1200]
        result.append(item)
    return result
