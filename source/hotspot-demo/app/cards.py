"""把数据库草稿整理成审核卡片需要的数据（本地网页和飞书共用）。"""

from __future__ import annotations


def review_card(draft: dict) -> dict:
    if draft.get("commit_sha"):
        status = "committed"
    elif draft.get("review_action") == "approved":
        status = "approved"
    elif draft.get("review_action") == "rejected":
        status = "rejected"
    else:
        status = "pending"
    return {
        "article_id": draft["article_id"],
        "title": draft["title"],
        "summary": draft["summary"],
        "tags": draft["tags"],
        "dimension": draft["dimension"],
        "draft_hash": draft["draft_hash"],
        "model": f"{draft.get('model_alias')}/{draft.get('model_version')}",
        "source": draft.get("source"),
        "url": draft.get("url"),
        "status": status,
        "reviewer": draft.get("reviewer"),
        "reviewed_at": draft.get("reviewed_at"),
        "review_reason": draft.get("review_reason"),
        "commit_sha": draft.get("commit_sha"),
        "commit_file": draft.get("commit_file"),
        "committed_at": draft.get("committed_at"),
    }
