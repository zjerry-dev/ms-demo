"""第 1 课：读取 RSS，把文章标题和链接存进 SQLite。

RSS 是什么：一个网站把“最近更新了哪些文章”整理成一份 XML 列表，
每条通常有 title（标题）、link（链接）、description（摘要）、pubDate（发布时间）。

运行示例（在 hotspot-demo 目录下）：
    python -m app.collect --source "量子位" --max-items 5
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.request import Request, urlopen

from app import db, network

ROOT = Path(__file__).resolve().parent.parent
FEEDS_FILE = ROOT / "config" / "feeds.json"
USER_AGENT = "HotspotDemo/0.1 (learning project)"


def load_feeds() -> list[dict]:
    with FEEDS_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def fetch_bytes(url: str, timeout: int = 15) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def local_tag(tag: str) -> str:
    # XML 里可能带命名空间：{http://...}title → title
    return tag.rsplit("}", 1)[-1]


def child(elem: ET.Element, name: str) -> ET.Element | None:
    for c in elem:
        if local_tag(c.tag) == name:
            return c
    return None


def child_text(elem: ET.Element, *names: str) -> str:
    for name in names:
        el = child(elem, name)
        if el is not None and el.text:
            return el.text.strip()
    return ""


def parse_feed(xml_bytes: bytes, feed: dict) -> list[dict]:
    """把 RSS 2.0 或 Atom 的 XML 变成文章字典列表。"""
    root = ET.fromstring(xml_bytes)
    if local_tag(root.tag) == "rss":
        channel = child(root, "channel")
        items = (
            [c for c in channel if local_tag(c.tag) == "item"]
            if channel is not None
            else []
        )
    else:  # Atom
        items = [c for c in root if local_tag(c.tag) == "entry"]

    articles = []
    for item in items:
        title = child_text(item, "title")
        link_el = child(item, "link")
        url = ""
        if link_el is not None:
            url = (link_el.get("href") or link_el.text or "").strip()
        if not title or not url:
            continue

        summary = strip_html(
            child_text(item, "description", "summary", "content", "encoded")
        )
        published = child_text(item, "pubDate", "published", "updated")
        articles.append(
            {
                "url": url,
                "title": title,
                "source": feed["name"],
                "region": feed.get("region"),
                "summary": summary[:2000],
                "published_at": published,
            }
        )
    return articles


def collect_enabled(
    conn,
    *,
    max_items: int = 5,
    timeout: int = 15,
) -> dict:
    """抓取所有已启用 RSS 来源；返回结构化结果，供自动流程复用。"""
    network.require_profile(conn, "public")
    feeds = [feed for feed in load_feeds() if feed.get("enabled", True)]
    report = {
        "feeds_checked": 0,
        "items_checked": 0,
        "duplicates": 0,
        "new": [],
        "skipped": [],
        "errors": [],
    }
    for feed in feeds:
        name = feed.get("name") or feed.get("url") or "未命名来源"
        url = feed.get("url") or ""
        if "${RSSHUB_BASE}" in url:
            report["skipped"].append({"source": name, "reason": "RSSHub 地址未配置"})
            continue
        report["feeds_checked"] += 1
        try:
            xml_bytes = fetch_bytes(url, timeout=timeout)
            articles = parse_feed(xml_bytes, feed)
        except Exception as exc:  # 一个来源失败不影响其他来源
            report["errors"].append(
                {"source": name, "error": f"{type(exc).__name__}: {exc}"[:500]}
            )
            continue
        inspected = articles[:max_items]
        report["items_checked"] += len(inspected)
        for article in inspected:
            if db.save_article(conn, article):
                report["new"].append(
                    {
                        "title": article["title"],
                        "url": article["url"],
                        "source": article.get("source"),
                    }
                )
            else:
                report["duplicates"] += 1
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="第 1 课：抓取 RSS 并保存到 SQLite")
    parser.add_argument("--source", help="只抓某个来源（feeds.json 里的 name），例如 量子位")
    parser.add_argument("--max-items", type=int, default=5, help="每个来源只看 RSS 里的前 N 条，默认 5")
    parser.add_argument("--timeout", type=int, default=15, help="请求超时秒数，默认 15")
    args = parser.parse_args()

    all_feeds = load_feeds()
    if args.source:
        feeds = [f for f in all_feeds if f["name"] == args.source]
        if not feeds:
            print(f"找不到来源：{args.source}")
            print("可选来源：")
            for f in all_feeds:
                print(" -", f["name"])
            return 1
    else:
        feeds = [f for f in all_feeds if f.get("enabled", True)]

    socket.setdefaulttimeout(args.timeout)
    conn = db.connect()
    db.init_db(conn)

    try:
        network.require_profile(conn, "public")
    except network.NetworkBlockedError as exc:
        print(f"无法抓取 RSS：{exc}")
        conn.close()
        return 2

    total_new = 0
    for feed in feeds:
        url = feed["url"]
        if "${RSSHUB_BASE}" in url:
            print(f"[跳过] {feed['name']}: 还没配置 RSSHub 地址")
            continue

        print(f"\n=== 来源：{feed['name']} ===")
        try:
            xml_bytes = fetch_bytes(url, timeout=args.timeout)
            articles = parse_feed(xml_bytes, feed)
        except Exception as exc:  # 一个来源失败不影响其他来源
            print(f"[失败] {type(exc).__name__}: {exc}")
            continue

        inspected = articles[: args.max_items]
        saved = 0
        for article in inspected:
            if db.save_article(conn, article):
                saved += 1
                total_new += 1
                print(f"[新] {article['title']}")
                print(f"     {article['url']}")
            else:
                print(f"[重复] {article['title']}")
        print(f"本次检查 {len(inspected)} 条，新保存 {saved} 篇（RSS 共 {len(articles)} 条）")

    conn.close()
    print(f"\n完成：本次新保存 {total_new} 篇。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
