"""本地模拟“内网模型”。

这是一个**演示用的确定性模型桩**，不是真正的大模型，也不代表任何真实公司
或真实模型服务。它只实现当前项目清洗提示词需要的
OpenAI 兼容 chat/completions 响应，用于在没有内网模型凭据时验证：

    app.llm → 本地模型接口 → mock 规则清洗 → 草稿

真实接入时应把这个本地模拟接口换成真实的内网模型接口。
"""

from __future__ import annotations

import json
import re
import time

from app import clean

MODEL_ID = "hotspot-intranet-sim"
MODEL_LABEL = "hotspot-intranet-sim (模拟)"

_TITLE_RE = re.compile(r"^文章标题：(.+)$", re.MULTILINE)
_CONTENT_MARKER = "\n文章原文：\n"


def _message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
        return "\n".join(parts)
    return str(content or "")


def _extract_article(user_prompt: str) -> tuple[str, str]:
    title_match = _TITLE_RE.search(user_prompt)
    title = title_match.group(1).strip() if title_match else ""
    if _CONTENT_MARKER in user_prompt:
        content = user_prompt.split(_CONTENT_MARKER, 1)[1]
    elif "文章原文：" in user_prompt:
        content = user_prompt.split("文章原文：", 1)[1].lstrip("\n")
    else:
        content = ""
    return title, content.strip()


def _simulate_cleaning(user_prompt: str) -> str:
    title, content = _extract_article(user_prompt)
    if not title or not content:
        raise ValueError("模拟内网模型无法从提示词中提取文章标题或正文")
    article = {"title": title, "content": content}
    dimensions = clean.load_dimensions()
    watchlist = clean.load_watchlist()
    cleaned = clean.mock_clean(article, dimensions, watchlist)
    cleaned = clean.validate_cleaned(cleaned, dimensions)
    return json.dumps(cleaned, ensure_ascii=False)


def chat_completion(payload: dict) -> dict:
    """返回一个 OpenAI chat/completions 形状的响应。"""
    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise ValueError("messages 必须是数组")

    system_parts: list[str] = []
    user_parts: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        text = _message_text(message.get("content"))
        if message.get("role") == "system":
            system_parts.append(text)
        elif message.get("role") == "user":
            user_parts.append(text)

    system_prompt = "\n".join(system_parts)
    user_prompt = "\n".join(user_parts)
    if "请清洗下面这篇文章" in user_prompt or "行业知识库编辑" in system_prompt:
        content = _simulate_cleaning(user_prompt)
    else:
        content = (
            "这是本地演示用的「内网模型（模拟）」。"
            "当前只支持行业知识库文章清洗任务，不是真实的 AI 模型。"
        )

    return {
        "id": f"chatcmpl-hotspot-sim-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": MODEL_LABEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
