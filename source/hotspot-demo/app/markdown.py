"""第 6 课：把草稿渲染成知识库 Markdown（front matter + 摘要 + 正文）。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit


def normalize_url(url: str) -> str:
    """去掉片段、统一大小写和末尾斜杠，生成稳定的文章标识依据。"""
    parts = urlsplit(url.strip())
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/") or "/",
            parts.query,
            "",
        )
    )


def stable_content_id(url: str) -> str:
    """稳定内容 ID：由规范化 URL 算出的 16 位十六进制字符串。

    标题变化不会产生新 ID / 新文件；同一 URL 反复提交会落到同一个文件。
    """
    normalized = normalize_url(url)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _iso_to_z(value: str | None) -> str:
    if not value:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _yaml_string(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _strip_duplicate_title(body: str, title: str) -> str:
    """mock 的正文第一行常常就是标题，生成页面时避免标题出现两次。"""
    lines = body.lstrip("\n").splitlines()
    if lines and lines[0].strip().lstrip("#").strip() == title:
        lines = lines[1:]
    return "\n".join(lines).lstrip("\n")


def render_markdown(draft: dict, article: dict, updated_at: str) -> str:
    title = draft["title"].strip()
    tags = list(draft["tags"])
    url = article["url"]
    created = _iso_to_z(draft.get("created_at"))
    updated = _iso_to_z(updated_at)
    body = _strip_duplicate_title((draft.get("body") or "").strip(), title)
    summary = " ".join((draft.get("summary") or "").split())

    front_matter = [
        "---",
        f"title: {_yaml_string(title)}",
        'type: "industry-hotspot"',
        f"tags: {json.dumps(tags, ensure_ascii=False)}",
        "sources:",
        f"  - {_yaml_string(url)}",
        f"created: {_yaml_string(created)}",
        f"updated: {_yaml_string(updated)}",
        f"dimension: {_yaml_string(draft['dimension'])}",
        "---",
    ]
    content = [
        "",
        f"# {title}",
        "",
        f"> 摘要：{summary}",
        "",
        body,
        "",
        "---",
        "",
        f"原文链接：{url}",
        f"抓取时间：{article.get('fetched_at') or ''}",
        "",
    ]
    return "\n".join(front_matter + content)
