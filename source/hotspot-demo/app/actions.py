"""审核 + 入库的共用动作层。

本地的网页审核页（第 7 课）和以后的飞书回调都调用这里，
避免两边各写一套“白名单 + 审核 + 提交”的逻辑。
"""

from __future__ import annotations

from app import db, publish, review


def require_reviewer(reviewer: str) -> None:
    if not review.is_reviewer_allowed(reviewer):
        allowed = "、".join(review.load_reviewers()) or "（空）"
        raise PermissionError(
            f"审核人「{reviewer}」不在白名单里；当前本地白名单：{allowed}"
        )


def approve_and_publish(
    conn,
    article_id: int,
    draft_hash: str,
    reviewer: str,
    reason: str | None = None,
) -> dict:
    """确认草稿，并立即执行 Markdown 生成 + 本地 git 提交（幂等）。"""
    require_reviewer(reviewer)
    draft = db.get_draft(conn, article_id)
    if draft is None:
        raise LookupError(f"id={article_id} 还没有草稿")
    if draft["draft_hash"] != draft_hash:
        raise ValueError("草稿已经变化，请刷新后再确认")
    if db.has_commit(conn, article_id, draft_hash):
        commit = db.latest_commit(conn, article_id) or {}
        return {
            "article_id": article_id,
            "draft_hash": draft_hash,
            "reviewer": reviewer,
            "already_committed": True,
            "commit_sha": commit.get("commit_sha"),
            "file_path": commit.get("file_path"),
        }

    latest = db.latest_approval(conn, article_id, draft["draft_hash"])
    if latest is None or latest["action"] != "approved":
        db.save_approval(
            conn, article_id, draft["draft_hash"], "approved", reviewer, reason
        )
    publish.ensure_repo()
    saved = publish.publish_one(conn, draft)
    return {
        "article_id": article_id,
        "draft_hash": draft_hash,
        "reviewer": reviewer,
        "already_committed": False,
        "commit_sha": saved["commit_sha"],
        "file_path": saved["file"],
        "pushed": saved.get("pushed", False),
        "remote_branch": saved.get("remote_branch"),
    }


def reject_draft(
    conn,
    article_id: int,
    draft_hash: str,
    reviewer: str,
    reason: str | None = None,
) -> dict:
    """拒绝草稿；已经入库的草稿不允许在审核页直接拒绝。"""
    require_reviewer(reviewer)
    draft = db.get_draft(conn, article_id)
    if draft is None:
        raise LookupError(f"id={article_id} 还没有草稿")
    if draft["draft_hash"] != draft_hash:
        raise ValueError("草稿已经变化，请刷新后再操作")
    if db.has_commit(conn, article_id, draft_hash):
        raise ValueError("这一版草稿已经入库，需要走回滚流程")

    latest = db.latest_approval(conn, article_id, draft["draft_hash"])
    if latest is not None and latest["action"] == "rejected":
        return {
            "article_id": article_id,
            "draft_hash": draft_hash,
            "reviewer": latest["reviewer"],
            "already_rejected": True,
        }
    db.save_approval(
        conn, article_id, draft["draft_hash"], "rejected", reviewer, reason
    )
    return {
        "article_id": article_id,
        "draft_hash": draft_hash,
        "reviewer": reviewer,
        "already_rejected": False,
    }
