"""给飞书里的 DSH Agent 用的本地查询/记录工具。

在 hotspot-demo 目录运行：
    .venv\\Scripts\\python.exe -m app.agent_cli search "液冷"
    .venv\\Scripts\\python.exe -m app.agent_cli knowledge-add \
        --title "标题" --content "查证后的摘要" \
        --source-name "来源名" --url "https://..."

它只读写本地 SQLite：articles（文章）、agent_knowledge（Agent 查证笔记），
不会确认审核，也不会绕过来源白名单或改动业务文章。
"""

from __future__ import annotations

import argparse
import json
import re
import sys

from app import agent_knowledge, db, job_queue


def _terms(query: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]+", query or "")[:6]


def search_articles(conn, query: str, limit: int = 5) -> list[dict]:
    limit = max(1, min(int(limit), 20))
    terms = _terms(query)
    base = """
        SELECT a.id, a.title, a.url, a.source, a.published_at, a.summary,
               CASE WHEN d.id IS NULL THEN 0 ELSE 1 END AS has_draft
        FROM articles a LEFT JOIN drafts d ON d.article_id = a.id
    """
    if not terms:
        rows = conn.execute(
            base + " ORDER BY a.id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        where = " OR ".join(
            ["a.title LIKE ? OR a.content LIKE ? OR a.summary LIKE ?" for _ in terms]
        )
        params: list[str] = []
        for term in terms:
            like = f"%{term}%"
            params.extend([like, like, like])
        rows = conn.execute(
            base + f" WHERE {where} ORDER BY a.id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        summary = str(item.get("summary") or "").strip()
        item["summary"] = summary[:300]
        result.append(item)
    return result


def list_jobs(conn, limit: int = 5) -> list[dict]:
    rows = job_queue.list_jobs(conn, limit=limit)
    return [
        {
            "id": row["id"],
            "status": row["status"],
            "stage": row["stage"],
            "attempts": row["attempts"],
            "article_id": row.get("article_id"),
            "error": row.get("error"),
        }
        for row in rows
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="飞书 Agent 的本地查询/知识记录工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="同时搜索本地文章和 Agent 知识")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=5)

    p_articles = sub.add_parser("articles", help="只搜索本地文章")
    p_articles.add_argument("query")
    p_articles.add_argument("--limit", type=int, default=5)

    p_ksearch = sub.add_parser("knowledge-search", help="只搜索 Agent 知识")
    p_ksearch.add_argument("query")
    p_ksearch.add_argument("--limit", type=int, default=5)

    p_add = sub.add_parser("knowledge-add", help="保存查证后的知识摘要")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--content", required=True)
    p_add.add_argument("--source-name", default="")
    p_add.add_argument("--url", default="")

    p_jobs = sub.add_parser("jobs", help="查看最近的后台采集任务")
    p_jobs.add_argument("--limit", type=int, default=5)
    return parser


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args()
    conn = db.connect()
    try:
        db.init_db(conn)
        if args.command == "search":
            payload = {
                "query": args.query,
                "articles": search_articles(conn, args.query, args.limit),
                "knowledge": agent_knowledge.search_knowledge(
                    conn, args.query, args.limit
                ),
            }
        elif args.command == "articles":
            payload = search_articles(conn, args.query, args.limit)
        elif args.command == "knowledge-search":
            payload = agent_knowledge.search_knowledge(conn, args.query, args.limit)
        elif args.command == "knowledge-add":
            row_id = agent_knowledge.add_knowledge(
                conn,
                args.title,
                args.content,
                source_name=args.source_name,
                source_url=args.url,
            )
            payload = {
                "ok": True,
                "id": row_id,
                "message": "已保存到 Agent 知识库",
            }
        elif args.command == "jobs":
            payload = list_jobs(conn, args.limit)
        else:
            raise ValueError("未知命令")
    finally:
        conn.close()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
