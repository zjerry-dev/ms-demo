"""第 8 课：模拟“飞书群里 @机器人 + URL”的入口。

收到一个链接后：
1. 校验协议和来源域名白名单；
2. 如果是新链接，抓页面、提取标题和正文，存成一篇新文章；
3. 如果是已有文章但没有正文，补抓正文；
4. 清洗成草稿（mock 或模型），等待审核。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.ingest --url "https://www.qbitai.com/..."
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import sys
import warnings
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from app import clean, db, markdown, network, settings

warnings.filterwarnings("ignore", message=r".*SOCKS support.*")
import trafilatura  # noqa: E402

ROOT = settings.ROOT
FEEDS_FILE = ROOT / "config" / "feeds.json"
ALLOWLIST_FILE = ROOT / "config" / "url_allowlist.json"
USER_AGENT = "HotspotDemo/0.1 (learning project)"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)
MAX_BYTES = 2_000_000


def normalize_host(value: str) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = urlsplit(raw).hostname or ""
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0]
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def allowed_hosts() -> list[str]:
    """RSS 来源域名 + config/url_allowlist.json 里额外放行的文章域名。"""
    feeds = json.loads(FEEDS_FILE.read_text(encoding="utf-8"))
    hosts: set[str] = set()
    for feed in feeds:
        url = str(feed.get("url") or "")
        if not url.startswith(("http://", "https://")):
            continue
        host = normalize_host(url)
        if host:
            hosts.add(host)

    if ALLOWLIST_FILE.exists():
        data = json.loads(ALLOWLIST_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            extras = data.get("extra_domains", [])
        elif isinstance(data, list):
            extras = data
        else:
            extras = []
        for item in extras:
            if isinstance(item, str):
                host = normalize_host(item)
                if host:
                    hosts.add(host)
    return sorted(hosts)


def host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower()
    return any(host == item or host.endswith("." + item) for item in allowed)


def validate_url(url: str) -> tuple[str, str]:
    raw = (url or "").strip()
    if not raw:
        raise ValueError("URL 不能为空")
    normalized = markdown.normalize_url(raw)
    parts = urlsplit(normalized)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("只支持 http/https 链接")
    allowed = allowed_hosts()
    if not host_allowed(parts.hostname, allowed):
        raise ValueError(
            "这个域名不在来源白名单里。当前允许："
            + "、".join(allowed)
        )
    return raw, normalized


def fetch_page(url: str, timeout: int = 20) -> tuple[str, str]:
    host = (urlsplit(url).hostname or "").lower()
    # 微信公众平台会对默认爬虫 UA 返回“环境异常，完成验证后即可继续访问”的
    # 拦截页；普通浏览器 UA 可得到文章页（已验证）。其他来源仍用项目 UA。
    if host == "mp.weixin.qq.com" or host.endswith(".mp.weixin.qq.com"):
        user_agent = BROWSER_USER_AGENT
    else:
        user_agent = USER_AGENT
    request = Request(url, headers={"User-Agent": user_agent})
    with urlopen(request, timeout=timeout) as response:
        final_url = response.geturl() or url
        final_host = (urlsplit(final_url).hostname or "").lower()
        if not host_allowed(final_host, allowed_hosts()):
            raise ValueError(f"链接被重定向到了未登记域名：{final_host}")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raw = raw[:MAX_BYTES]
    return raw.decode("utf-8", "replace"), final_url


def parse_article(html: str, url: str) -> dict:
    meta = None
    try:
        meta = trafilatura.extract_metadata(html, default_url=url)
    except Exception:
        meta = None
    content = trafilatura.extract(
        html, url=url, include_comments=False, include_tables=True
    )
    if not content or len(content.strip()) < 80:
        raise ValueError("网页里没提取出足够的正文（可能需要登录、被反爬，或不是文章页）")

    title = (getattr(meta, "title", None) or "").strip() if meta is not None else ""
    if not title:
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        if match:
            title = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    description = (
        (getattr(meta, "description", None) or "").strip() if meta is not None else ""
    )
    date = (getattr(meta, "date", None) or "").strip() if meta is not None else ""
    sitename = (
        (getattr(meta, "sitename", None) or "").strip() if meta is not None else ""
    )
    content = content.strip()
    return {
        "title": title or url,
        "content": content,
        "summary": description[:300] or content[:300],
        "published_at": date,
        "sitename": sitename,
    }


def fetch_article_for_url(
    conn,
    url: str,
    source: str = "本地模拟群",
    timeout: int = 20,
) -> tuple[dict, bool]:
    """抓取并保存 URL 对应的文章；只做抓取，不负责清洗。"""
    _raw_url, normalized_url = validate_url(url)
    article = db.get_article_by_url(conn, normalized_url)
    article_existed = article is not None

    if article is None:
        network.require_profile(conn, "public")
        html, final_url = fetch_page(normalized_url, timeout=timeout)
        extracted = parse_article(html, final_url)
        display_source = (
            f"{extracted['sitename']}（链接提交）"
            if extracted["sitename"]
            else source
        )
        db.save_article(
            conn,
            {
                "url": normalized_url,
                "title": extracted["title"],
                "source": display_source,
                "region": "domestic",
                "summary": extracted["summary"],
                "published_at": extracted["published_at"],
            },
        )
        article = db.get_article_by_url(conn, normalized_url)
        if article is None:
            raise RuntimeError("文章保存失败")
        db.update_article_content(conn, article["id"], extracted["content"])
        article = db.get_article(conn, article["id"])
    elif not (article.get("content") or "").strip():
        network.require_profile(conn, "public")
        html, final_url = fetch_page(article["url"], timeout=timeout)
        extracted = parse_article(html, final_url)
        db.update_article_content(conn, article["id"], extracted["content"])
        article = db.get_article(conn, article["id"])
    return article, article_existed


def ingest_url(
    conn,
    url: str,
    source: str = "本地模拟群",
    timeout: int = 20,
) -> dict:
    """入口：URL →（必要时抓取正文）→ 清洗草稿。返回任务信息。"""
    article, article_existed = fetch_article_for_url(
        conn, url, source=source, timeout=timeout
    )

    existing_draft = db.get_draft(conn, article["id"])
    if (
        existing_draft is not None
        and existing_draft.get("content_hash") == article.get("content_hash")
    ):
        return {
            "article_id": article["id"],
            "title": article["title"],
            "url": article["url"],
            "draft_hash": existing_draft["draft_hash"],
            "existing": True,
            "article_existed": article_existed,
            "provider": existing_draft.get("model_alias") or "existing",
            "model": f"{existing_draft.get('model_alias')}/{existing_draft.get('model_version')}",
            "message": "这个链接已经有草稿，没有重复抓取/清洗",
        }

    provider = clean.pick_provider("auto")
    result = clean.clean_and_save(conn, article, provider)
    return {
        "article_id": article["id"],
        "title": article["title"],
        "url": article["url"],
        "draft_hash": result["draft_hash"],
        "existing": False,
        "article_existed": article_existed,
        "provider": provider,
        "model": f"{result['model_alias']}/{result['model_version']}",
        "message": "已抓取正文并生成草稿",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="第 8 课：模拟 @机器人 + URL 的入口")
    parser.add_argument("--url", required=True, help="要提交的文章链接")
    parser.add_argument("--source", default="命令行提交", help="来源说明")
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()

    conn = db.connect()
    db.init_db(conn)
    try:
        result = ingest_url(conn, args.url, source=args.source, timeout=args.timeout)
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}")
        return 1
    finally:
        conn.close()

    print(f"article_id={result['article_id']}  标题={result['title']}")
    print(f"draft_hash={result['draft_hash']}  model={result['model']}")
    print(result["message"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
