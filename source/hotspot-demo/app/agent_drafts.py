"""Agent 生成的草稿保存入口。

这个入口只保存草稿，不确认、不拒绝、不提交入库。
人工审核必须继续通过审核页或后续审核入口完成。
"""

from __future__ import annotations

import re

from app import clean, db

TAG_SPLIT = re.compile(r"[,，、;；\n]+")


def parse_tags(value: object) -> list[str]:
    """支持逗号分隔字符串或数组，并保持顺序去重。"""
    if isinstance(value, str):
        raw_items = TAG_SPLIT.split(value)
    elif isinstance(value, list):
        raw_items = value
    else:
        raw_items = []
    tags: list[str] = []
    for item in raw_items:
        tag = str(item).strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def save_agent_draft(conn, payload: dict) -> dict:
    """校验并保存 Agent 生成的待审核草稿。"""
    try:
        article_id = int(payload.get("article_id"))
    except (TypeError, ValueError) as exc:
        raise ValueError("article_id 必须是数字") from exc

    article = db.get_article(conn, article_id)
    if article is None:
        raise LookupError(f"找不到 id={article_id} 的文章")
    if not (article.get("content") or "").strip():
        raise ValueError("文章还没有正文，不能生成清洗草稿")

    current_draft = db.get_draft(conn, article_id)
    if current_draft is not None and db.has_commit(
        conn, article_id, current_draft["draft_hash"]
    ):
        raise ValueError("这篇文章当前草稿已经入库，Agent 不能直接覆盖")

    dimensions = clean.load_dimensions()
    cleaned = clean.validate_cleaned(
        {
            "title": str(payload.get("title") or article["title"]).strip(),
            "summary": str(payload.get("summary") or "").strip(),
            "tags": parse_tags(payload.get("tags")),
            "dimension": str(payload.get("dimension") or "").strip(),
            "body": str(payload.get("body") or "").strip(),
        },
        dimensions,
    )
    model_version = str(payload.get("model") or "agent").strip()[:80] or "agent"
    saved = db.save_draft(
        conn,
        article_id,
        cleaned,
        article.get("content_hash") or "",
        "dsh-agent",
        model_version,
    )
    return {
        "article_id": article_id,
        "title": cleaned["title"],
        "draft_hash": saved["draft_hash"],
        "model": f"dsh-agent/{model_version}",
        "review_required": True,
        "message": "草稿已保存为待审核，人工确认前不会入库。",
    }


def allowed_dimensions() -> list[str]:
    return clean.load_dimensions()
