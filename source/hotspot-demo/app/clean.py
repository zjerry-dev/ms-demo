"""第 4 课：用模型把文章清洗成结构化草稿。

两种模式：
    mock：不调用任何模型，用规则抽取摘要/标签/维度，先跑通流程（默认没有 key 时用）。
    llm ：调用 OpenAI 兼容的 chat/completions 接口。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.clean --limit 5
    .venv\\Scripts\\python.exe -m app.clean --provider llm --id 1
"""

from __future__ import annotations

import argparse
import json
import re
import sys

from app import db, llm, settings

ROOT = settings.ROOT
DIMENSIONS_FILE = ROOT / "config" / "dimensions.json"
WATCHLIST_FILE = ROOT / "config" / "watchlist.json"


def load_dimensions() -> list[str]:
    data = json.loads(DIMENSIONS_FILE.read_text(encoding="utf-8"))
    values = data.get("dimensions", []) if isinstance(data, dict) else data
    return [str(value).strip() for value in values if str(value).strip()]


def load_watchlist() -> dict[str, list[str]]:
    return json.loads(WATCHLIST_FILE.read_text(encoding="utf-8"))


def build_prompts(article: dict, dimensions: list[str]) -> tuple[str, str]:
    """构造给模型的 system 和 user 提示词。"""
    dim_text = "、".join(dimensions)
    content = (article.get("content") or "").strip()
    if len(content) > 12000:
        content = content[:12000] + "\n\n（原文过长，已截断）"

    system = (
        "你是行业知识库编辑。只能根据用户给出的文章原文整理内容，"
        "不得编造原文没有的事实、数字或引语。"
        "只输出一个 JSON 对象，不要输出 Markdown 代码块、注释或额外解释。"
    )
    user = (
        "请清洗下面这篇文章，并严格按以下 JSON 字段输出：\n"
        "{\n"
        '  "title": "清洗后的标题（忠实原文）",\n'
        '  "summary": "150~300 字中文摘要，必须来自原文",\n'
        '  "tags": ["3~6 个中文标签"],\n'
        f'  "dimension": "必须从这些维度中选择一个：{dim_text}",\n'
        '  "body": "清洗后的 Markdown 正文，可分段，保留关键信息，不要编造"\n'
        "}\n\n"
        f"文章标题：{article['title']}\n"
        f"来源：{article.get('source') or ''}\n"
        f"原文链接：{article['url']}\n"
        f"发布时间：{article.get('published_at') or ''}\n\n"
        f"文章原文：\n{content}\n"
    )
    return system, user


def parse_json_object(text: str) -> dict:
    """容忍模型把 JSON 包在 ```json 代码块里，或者前后带几句话。"""
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("模型回复里找不到 JSON 对象") from exc
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("模型输出的不是 JSON 对象")
    return data


def validate_cleaned(data: dict, dimensions: list[str]) -> dict:
    """字段和数据类型的最后一道检查；不合规就不允许继续往下走。"""
    title = str(data.get("title") or "").strip()
    summary = str(data.get("summary") or "").strip()
    body = str(data.get("body") or "").strip()
    dimension = str(data.get("dimension") or "").strip()

    raw_tags = data.get("tags")
    if not isinstance(raw_tags, list):
        raise ValueError("tags 必须是数组")
    tags: list[str] = []
    for tag in raw_tags:
        value = str(tag).strip()
        if value and value not in tags:
            tags.append(value)

    if not title:
        raise ValueError("title 为空")
    if len(summary) < 20:
        raise ValueError("summary 太短（至少 20 字）")
    if not tags:
        raise ValueError("tags 为空")
    if len(tags) > 10:
        tags = tags[:10]
    if dimension not in dimensions:
        raise ValueError(f"dimension「{dimension}」不在维度表里")
    if len(body) < 50:
        raise ValueError("body 太短（至少 50 字）")
    return {
        "title": title,
        "summary": summary,
        "tags": tags,
        "dimension": dimension,
        "body": body,
    }


def mock_clean(article: dict, dimensions: list[str], watchlist: dict[str, list[str]]) -> dict:
    """本地占位清洗：不调用模型，只用现成原文和规则，专门用来先跑通流程。"""
    content = (article.get("content") or "").strip()
    haystack = (article["title"] + "\n" + content).lower()

    # 摘要：取正文开头几句话
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    text = " ".join(lines)
    if text.startswith(article["title"]):
        text = text[len(article["title"]) :].strip()
    sentences = [s.strip() for s in re.split(r"(?<=[。！？!?])", text) if s.strip()]
    summary = "".join(sentences[:3]) or text[:240]
    if len(summary) > 320:
        summary = summary[:317] + "..."

    # 标签：在标题+正文里匹配监控词
    tags: list[str] = []
    for words in watchlist.values():
        for word in words:
            if word.lower() in haystack and word not in tags:
                tags.append(word)
                if len(tags) >= 5:
                    break
        if len(tags) >= 5:
            break
    if not tags:
        tags = ["行业热点"]

    # 维度：按标题+正文开头的关键词打分（真实清洗由模型来做，这里只是占位）
    head = (article["title"] + "\n" + content[:800]).lower()
    title_text = article["title"].lower()
    rules = {
        "算力基础设施": ["算力", "服务器", "数据中心", "液冷", "GPU", "NPU", "智算中心", "芯片", "交换机", "存储", "量子计算"],
        "AI与模型": ["AI", "大模型", "模型", "智能体", "Agent", "机器学习", "机器人", "多模态", "OpenAI", "智能"],
        "市场与政策": ["融资", "并购", "政策", "出口管制", "国产替代", "招投标", "供应链", "市场"],
        "行业应用": ["医疗", "金融", "制造", "教育", "零售", "交通", "能源", "短剧", "影视", "视频", "营销", "客服", "内容生产"],
    }
    scores = {
        dim: sum(head.count(w.lower()) + 3 * title_text.count(w.lower()) for w in words)
        for dim, words in rules.items()
        if dim in dimensions
    }
    dimension = max(scores, key=scores.get) if scores and max(scores.values()) > 0 else "其他"
    if dimension not in dimensions:
        dimension = dimensions[0] if dimensions else "其他"

    return {
        "title": article["title"],
        "summary": summary,
        "tags": tags,
        "dimension": dimension,
        "body": content,
    }


def clean_with_llm(article: dict, dimensions: list[str]) -> tuple[dict, str, str]:
    system_prompt, user_prompt = build_prompts(article, dimensions)
    result = llm.call_model(system_prompt, user_prompt)
    data = parse_json_object(result["content"])
    cleaned = validate_cleaned(data, dimensions)
    alias = llm.configured_model()
    version = result.get("model") or alias
    return cleaned, alias, version


def pick_provider(requested: str) -> str:
    provider = requested
    if provider == "auto":
        provider = "llm" if llm.is_configured() else "mock"
    if provider == "llm" and not llm.is_configured():
        raise RuntimeError(
            "模型未配置：请在 .env 里填 "
            "HOTSPOT_LLM_CHAT_URL / HOTSPOT_LLM_API_KEY / HOTSPOT_LLM_MODEL"
        )
    return provider


def clean_and_save(conn, article: dict, provider: str) -> dict:
    """清洗一篇文章并保存草稿；网页/机器人/命令行共用这一条路径。"""
    dimensions = load_dimensions()
    if provider == "mock":
        cleaned = validate_cleaned(
            mock_clean(article, dimensions, load_watchlist()), dimensions
        )
        alias, version = "mock", "mock-0.1"
    elif provider == "llm":
        cleaned, alias, version = clean_with_llm(article, dimensions)
    else:
        raise ValueError(f"未知 provider：{provider}")
    saved = db.save_draft(
        conn,
        article["id"],
        cleaned,
        article.get("content_hash") or "",
        alias,
        version,
    )
    return {
        "cleaned": cleaned,
        "model_alias": alias,
        "model_version": version,
        "draft_hash": saved["draft_hash"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="第 4 课：把文章清洗成结构化草稿")
    parser.add_argument("--limit", type=int, default=5, help="最多清洗几篇，默认 5")
    parser.add_argument("--id", type=int, help="只清洗指定 id 的文章")
    parser.add_argument("--force", action="store_true", help="已有草稿也重新清洗")
    parser.add_argument(
        "--provider",
        choices=["auto", "mock", "llm"],
        default="auto",
        help="auto=有模型配置就用 llm，否则用 mock",
    )
    args = parser.parse_args()

    try:
        provider = pick_provider(args.provider)
    except RuntimeError as exc:
        print(exc)
        return 1

    conn = db.connect()
    db.init_db(conn)

    if args.id:
        article = db.get_article(conn, args.id)
        if article is None:
            print(f"找不到 id={args.id} 的文章")
            return 1
        targets = [article]
    elif args.force:
        targets = []
        for row in db.list_articles(conn, limit=args.limit):
            article = db.get_article(conn, row["id"])
            if article is not None:
                targets.append(article)
    else:
        targets = db.articles_needing_clean(conn, limit=args.limit)

    if not targets:
        print("没有需要清洗的文章（都已经有对应正文的草稿）。")
        conn.close()
        return 0

    if provider == "mock":
        print("清洗方式：mock（本地占位，不调用任何模型）")
    else:
        print(f"清洗方式：llm（模型 {llm.configured_model()}）")
        print("注意：只应把公开文章内容发给外部模型，公司内部资料不要进入 demo。")

    ok = 0
    failed = 0
    for index, article in enumerate(targets, start=1):
        if not (article.get("content") or "").strip():
            print(f"[跳过] id={article['id']} 还没有正文，先跑 app.content")
            continue
        print(f"\n[{index}/{len(targets)}] {article['title']}")
        try:
            result = clean_and_save(conn, article, provider)
        except Exception as exc:
            print(f"[失败] {type(exc).__name__}: {exc}")
            failed += 1
            continue

        cleaned = result["cleaned"]
        alias = result["model_alias"]
        version = result["model_version"]
        saved = {"draft_hash": result["draft_hash"]}
        ok += 1
        print(f"[草稿] 维度={cleaned['dimension']} 标签={cleaned['tags']}")
        print(f"       draft_hash={saved['draft_hash'][:12]}… 模型={alias}/{version}")
        print(f"       摘要：{cleaned['summary'][:90]}…")

    conn.close()
    print(f"\n完成：成功 {ok} 篇，失败 {failed} 篇。")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
