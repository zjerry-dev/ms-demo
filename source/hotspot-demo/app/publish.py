"""第 6 课：把已确认的草稿生成 Markdown，提交到本地 git 知识库仓库；
配置了 CodeHub 远端时再推送。

本地知识库在项目的 knowledge-base/ 目录下，是一个独立的 git 仓库；
正式环境里把这个目录换成 CodeHub 仓库的工作副本即可。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.publish --limit 5
    .venv\\Scripts\\python.exe -m app.publish --id 1
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app import codehub, db, markdown, network, settings

ROOT = settings.ROOT
KB_DIR = ROOT / "knowledge-base"
KB_SUBDIR = "wiki-industry"
GIT_USER_NAME = "Hotspot Demo"
GIT_USER_EMAIL = "hotspot-demo@localhost"


def run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} 失败：{detail}")
    return result


def ensure_repo() -> bool:
    """没有就初始化本地知识库仓库，返回是否刚初始化。"""
    KB_DIR.mkdir(parents=True, exist_ok=True)
    if (KB_DIR / ".git").exists():
        return False
    run_git(KB_DIR, "init", "-b", "main")
    run_git(KB_DIR, "config", "user.name", GIT_USER_NAME)
    run_git(KB_DIR, "config", "user.email", GIT_USER_EMAIL)
    return True


def commit_message(article: dict, content_id: str, draft_hash: str) -> str:
    return (
        f"Add industry hotspot {content_id}\n\n"
        f"article_id: {article['id']}\n"
        f"content_id: {content_id}\n"
        f"draft_hash: {draft_hash}\n"
    )


def publish_one(conn, draft: dict) -> dict:
    network.require_profile(conn, "intranet")
    article = db.get_article(conn, draft["article_id"])
    if article is None:
        raise RuntimeError(f"找不到文章 {draft['article_id']}")

    content_id = markdown.stable_content_id(article["url"])
    rel_path = f"{KB_SUBDIR}/{content_id}.md"
    abs_path = KB_DIR / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)

    # 先确认远端没有本地缺少的提交；有分叉就停下来，避免覆盖 CodeHub。
    codehub.sync_before_commit(KB_DIR)

    updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    text = markdown.render_markdown(draft, article, updated_at=updated_at)
    abs_path.write_text(text, encoding="utf-8")

    run_git(KB_DIR, "add", rel_path)
    diff = run_git(KB_DIR, "diff", "--cached", "--quiet", "--", rel_path, check=False)
    if diff.returncode == 0:
        raise RuntimeError("文件内容没有变化，没有可提交的改动")
    run_git(KB_DIR, "commit", "-m", commit_message(article, content_id, draft["draft_hash"]), "--", rel_path)
    commit_sha = run_git(KB_DIR, "rev-parse", "HEAD").stdout.strip()

    remote_result = codehub.push(KB_DIR)
    saved = db.record_commit(
        conn, article["id"], content_id, draft["draft_hash"], commit_sha, rel_path
    )
    saved["title"] = article["title"]
    saved["file"] = rel_path
    saved["pushed"] = bool(remote_result)
    if remote_result:
        saved["remote_branch"] = remote_result["branch"]
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description="第 6 课：已确认草稿 → Markdown → 本地 git 提交")
    parser.add_argument("--limit", type=int, default=5, help="最多提交几篇，默认 5")
    parser.add_argument("--id", type=int, help="只提交指定 id 的文章")
    args = parser.parse_args()

    initialized = ensure_repo()
    if initialized:
        print(
            f"已初始化本地知识库仓库：{KB_DIR}（分支 main，本地提交身份 {GIT_USER_NAME}）"
        )

    conn = db.connect()
    db.init_db(conn)
    try:
        targets: list[dict] = []
        if args.id:
            draft = db.get_draft(conn, args.id)
            if draft is None:
                print(f"id={args.id} 还没有草稿")
                return 1
            latest = db.latest_approval(conn, args.id, draft["draft_hash"])
            if latest is None or latest["action"] != "approved":
                state = latest["action"] if latest else "待审核"
                print(f"拒绝提交：id={args.id} 当前这一版草稿还没有被确认（状态：{state}）")
                return 1
            if db.has_commit(conn, args.id, draft["draft_hash"]):
                print(f"id={args.id} 这一版草稿已经提交过，无需重复提交。")
                return 0
            targets = [draft]
        else:
            targets = db.publishable_drafts(conn, limit=args.limit)

        if not targets:
            print("没有可提交的草稿（需要：已确认 + 还没提交过）。")
            return 0

        ok = 0
        failed = 0
        for draft in targets:
            print(f"\n[提交] {draft['article_title']}")
            try:
                saved = publish_one(conn, draft)
            except Exception as exc:
                print(f"[失败] {type(exc).__name__}: {exc}")
                failed += 1
                continue
            ok += 1
            print(f"       文件：{saved['file']}")
            print(
                f"       commit：{saved['commit_sha'][:12]}…  "
                f"content_id={saved['content_id']}  "
                f"draft_hash={saved['draft_hash'][:12]}…"
            )

        print(f"\n完成：成功 {ok} 篇，失败 {failed} 篇。")
        return 0 if failed == 0 else 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
