"""第 5 课：本地审核草稿（查看、确认、拒绝）。

审核记录会绑定到具体一版草稿（draft_hash）：
如果草稿被重新清洗、指纹变了，旧的确认就不再算数。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.review list
    .venv\\Scripts\\python.exe -m app.review show 1
    .venv\\Scripts\\python.exe -m app.review approve 1 --by tester
    .venv\\Scripts\\python.exe -m app.review reject 2 --by tester --reason "摘要不准"
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from app import db, settings

ROOT = settings.ROOT
REVIEWERS_FILE = ROOT / "config" / "reviewers.json"


def load_reviewers() -> list[str]:
    data = json.loads(REVIEWERS_FILE.read_text(encoding="utf-8"))
    values = data.get("reviewers", []) if isinstance(data, dict) else data
    return [str(value).strip() for value in values if str(value).strip()]


def load_feishu_reviewers() -> list[str]:
    """飞书审核人的 open_id 白名单；支持 config 文件和环境变量覆盖。"""
    settings.load_dotenv()
    data = json.loads(REVIEWERS_FILE.read_text(encoding="utf-8"))
    values = data.get("feishu_open_ids", []) if isinstance(data, dict) else []
    ids = [str(value).strip() for value in values if str(value).strip()]
    extra = os.environ.get("HOTSPOT_FEISHU_REVIEWER_OPEN_IDS", "")
    for item in extra.split(","):
        item = item.strip()
        if item and item not in ids:
            ids.append(item)
    return ids


def is_reviewer_allowed(reviewer: str) -> bool:
    return reviewer in load_reviewers() or reviewer in load_feishu_reviewers()


def state_text(action: str | None) -> str:
    if action == "approved":
        return "已确认"
    if action == "rejected":
        return "已拒绝"
    return "待审核"


def cmd_list(conn) -> int:
    drafts = db.list_drafts(conn)
    if not drafts:
        print("还没有草稿，先跑第 4 课：python -m app.clean --limit 5")
        return 0
    print("ID | 状态 | 维度 | 模型 | 标题")
    for draft in drafts:
        print(
            f"{draft['article_id']} | {state_text(draft['review_action'])} | "
            f"{draft['dimension']} | {draft['model_alias']} | {draft['article_title']}"
        )
    return 0


def cmd_show(conn, article_id: int, full: bool) -> int:
    article = db.get_article(conn, article_id)
    draft = db.get_draft(conn, article_id)
    if article is None or draft is None:
        print(f"找不到 id={article_id} 的文章草稿")
        return 1
    latest = db.latest_approval(conn, article_id, draft["draft_hash"])
    print(f"文章：{article['title']}")
    print(f"链接：{article['url']}")
    print(f"来源：{article.get('source')}  发布时间：{article.get('published_at')}")
    print(f"草稿模型：{draft['model_alias']}/{draft['model_version']}")
    print(f"draft_hash：{draft['draft_hash']}")
    print(f"审核状态：{state_text(latest['action'] if latest else None)}")
    if latest:
        print(f"审核人：{latest['reviewer']}  时间：{latest['created_at']}")
        if latest.get("reason"):
            print(f"原因：{latest['reason']}")
    print(f"维度：{draft['dimension']}")
    print(f"标签：{', '.join(draft['tags'])}")
    print(f"摘要：{draft['summary']}")
    body = draft["body"]
    if full:
        print(f"\n正文（共 {len(body)} 字）：\n{body}")
    else:
        print(f"\n正文（前 800 字，共 {len(body)} 字；加 --full 看全部）：\n{body[:800]}")
    history = db.approval_history(conn, article_id)
    if history:
        print("\n审核记录（新→旧）：")
        for record in history:
            reason = f"，原因：{record['reason']}" if record.get("reason") else ""
            print(
                f"  - {record['created_at']} {record['action']} "
                f"by {record['reviewer']} (draft {record['draft_hash'][:12]}…){reason}"
            )
    return 0


def cmd_decide(conn, args, action: str) -> int:
    reviewer = args.by
    reviewers = load_reviewers()
    if reviewer not in reviewers:
        print(f"审核人「{reviewer}」不在白名单里；当前白名单：{', '.join(reviewers) or '（空）'}")
        return 1
    draft = db.get_draft(conn, args.article_id)
    if draft is None:
        print(f"id={args.article_id} 还没有草稿，先跑第 4 课")
        return 1
    latest = db.latest_approval(conn, args.article_id, draft["draft_hash"])
    if latest is not None and latest["action"] == action:
        print(f"这篇文章当前这版草稿已经是「{state_text(action)}」状态，无需重复操作。")
        return 0
    record = db.save_approval(
        conn,
        args.article_id,
        draft["draft_hash"],
        action,
        reviewer,
        getattr(args, "reason", None),
    )
    print(
        f"{state_text(action)}：article_id={args.article_id}，审核人={reviewer}，"
        f"draft_hash={record['draft_hash'][:12]}…"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="第 5 课：本地审核草稿")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出草稿和审核状态")

    show_parser = sub.add_parser("show", help="查看一篇草稿")
    show_parser.add_argument("article_id", type=int)
    show_parser.add_argument("--full", action="store_true", help="显示完整正文")

    approve_parser = sub.add_parser("approve", help="确认草稿")
    approve_parser.add_argument("article_id", type=int)
    approve_parser.add_argument("--by", required=True, help="审核人（必须在白名单里）")
    approve_parser.add_argument("--reason", default=None, help="可选备注")

    reject_parser = sub.add_parser("reject", help="拒绝草稿")
    reject_parser.add_argument("article_id", type=int)
    reject_parser.add_argument("--by", required=True, help="审核人（必须在白名单里）")
    reject_parser.add_argument("--reason", default=None, help="拒绝原因")

    args = parser.parse_args()
    conn = db.connect()
    db.init_db(conn)
    try:
        if args.command == "list":
            return cmd_list(conn)
        if args.command == "show":
            return cmd_show(conn, args.article_id, args.full)
        if args.command == "approve":
            return cmd_decide(conn, args, "approved")
        if args.command == "reject":
            return cmd_decide(conn, args, "rejected")
    finally:
        conn.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
