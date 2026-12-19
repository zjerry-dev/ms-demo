"""第 3 课：抓文章正文。

RSS 只提供标题/摘要，真正的正文在文章网页的 HTML 里。
这里用 trafilatura 从 HTML 中提取主要正文，再存回 articles.content。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.content --limit 5
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
import warnings
from urllib.request import Request, urlopen

from app import db, network

warnings.filterwarnings("ignore", message=r".*SOCKS support.*")
import trafilatura  # noqa: E402  上面先关掉无关的 socks 警告

USER_AGENT = "HotspotDemo/0.1 (learning project)"
MAX_HTML_BYTES = 2_000_000


def fetch_html(url: str, timeout: int = 20) -> str:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_HTML_BYTES + 1)
    # 超过上限就截断，防止异常大的网页占满内存
    if len(raw) > MAX_HTML_BYTES:
        raw = raw[:MAX_HTML_BYTES]
    return raw.decode("utf-8", "replace")


def extract_article_text(html: str, url: str) -> str | None:
    """去掉导航、广告等，只保留正文；抽不出来返回 None。"""
    return trafilatura.extract(
        html,
        url=url,
        include_comments=False,
        include_tables=True,
    )


def fetch_missing_content(
    conn,
    *,
    limit: int = 5,
    timeout: int = 20,
    delay: float = 0.2,
) -> dict:
    """抓取还没有正文的文章；返回结构化结果，供自动流程复用。"""
    network.require_profile(conn, "public")
    targets = db.articles_needing_content(conn, limit=limit)
    report = {"checked": len(targets), "ok": [], "failed": []}
    for article in targets:
        try:
            html = fetch_html(article["url"], timeout=timeout)
            text = extract_article_text(html, article["url"])
        except Exception as exc:
            report["failed"].append(
                {
                    "article_id": article["id"],
                    "title": article["title"],
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                }
            )
            continue
        if not text or len(text.strip()) < 80:
            report["failed"].append(
                {
                    "article_id": article["id"],
                    "title": article["title"],
                    "error": f"没有提取出足够的正文（长度 {len(text or '')}）",
                }
            )
            continue
        text = text.strip()
        db.update_article_content(conn, article["id"], text)
        report["ok"].append(
            {
                "article_id": article["id"],
                "title": article["title"],
                "chars": len(text),
            }
        )
        if delay:
            time.sleep(delay)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="第 3 课：抓文章网页正文并存入 SQLite")
    parser.add_argument("--limit", type=int, default=5, help="最多处理几篇还没有正文的文章，默认 5")
    parser.add_argument("--id", type=int, help="只处理指定 id 的文章")
    parser.add_argument("--force", action="store_true", help="已有正文也重新抓")
    parser.add_argument("--timeout", type=int, default=20, help="请求超时秒数，默认 20")
    parser.add_argument("--delay", type=float, default=0.5, help="每篇之间等待几秒，默认 0.5")
    args = parser.parse_args()

    socket.setdefaulttimeout(args.timeout)
    conn = db.connect()
    db.init_db(conn)

    if args.id:
        article = db.get_article(conn, args.id)
        if article is None:
            print(f"找不到 id={args.id} 的文章")
            return 1
        targets = [article]
    elif args.force:
        targets = db.list_articles(conn, limit=args.limit)
    else:
        targets = db.articles_needing_content(conn, limit=args.limit)

    if not targets:
        print("没有需要抓正文的文章（可能都已经有正文，可以加 --force 重抓）。")
        return 0

    try:
        network.require_profile(conn, "public")
    except network.NetworkBlockedError as exc:
        print(f"无法抓取正文：{exc}")
        conn.close()
        return 2

    ok = 0
    failed = 0
    for index, article in enumerate(targets, start=1):
        print(f"\n[{index}/{len(targets)}] {article['title']}\n     {article['url']}")
        try:
            html = fetch_html(article["url"], timeout=args.timeout)
            text = extract_article_text(html, article["url"])
        except Exception as exc:
            print(f"[失败] {type(exc).__name__}: {exc}")
            failed += 1
            continue

        if not text or len(text.strip()) < 80:
            print(f"[失败] 没有提取出足够的正文（长度 {len(text or '')}）")
            failed += 1
            continue

        text = text.strip()
        content_hash = db.update_article_content(conn, article["id"], text)
        ok += 1
        print(f"[保存] 正文 {len(text)} 字，hash {content_hash[:12]}…")
        if args.delay:
            time.sleep(args.delay)

    conn.close()
    print(f"\n完成：成功 {ok} 篇，失败 {failed} 篇。")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
