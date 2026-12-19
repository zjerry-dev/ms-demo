"""演示链接池：给飞书聊天 Agent 提供已验证的公开文章链接。

只把链接池里、还没有进入 articles / ingest_jobs 的链接放进当前上下文，
避免 Agent 编造 URL，也避免反复推荐已经用过的演示链接。
"""

from __future__ import annotations

import json

from app import markdown, settings

DEMO_LINKS_FILE = settings.ROOT / "config" / "demo_links.json"


def load_links() -> list[dict]:
    try:
        data = json.loads(DEMO_LINKS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return []
    if not isinstance(data, list):
        return []
    links = []
    for item in data:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        links.append(
            {
                "title": str(item.get("title") or "未命名文章").strip(),
                "url": url,
                "note": str(item.get("note") or "").strip(),
            }
        )
    return links


def unused_links(conn, limit: int = 2) -> list[dict]:
    """排除已有文章或已有采集任务的链接。"""
    result = []
    for link in load_links():
        normalized = markdown.normalize_url(link["url"])
        if conn.execute(
            "SELECT 1 FROM articles WHERE url = ? LIMIT 1", (normalized,)
        ).fetchone():
            continue
        if conn.execute(
            "SELECT 1 FROM ingest_jobs WHERE url = ? LIMIT 1", (normalized,)
        ).fetchone():
            continue
        result.append(link)
        if len(result) >= limit:
            break
    return result
