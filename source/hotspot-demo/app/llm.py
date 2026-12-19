"""OpenAI 兼容的 chat/completions 客户端（只用标准库）。

需要三个环境变量（可写在项目根目录的 .env 文件里）：
    HOTSPOT_LLM_CHAT_URL  e.g. https://api.deepseek.com/chat/completions
    HOTSPOT_LLM_API_KEY
    HOTSPOT_LLM_MODEL     e.g. deepseek-chat
"""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app import settings

ENV_URL = "HOTSPOT_LLM_CHAT_URL"
ENV_KEY = "HOTSPOT_LLM_API_KEY"
ENV_MODEL = "HOTSPOT_LLM_MODEL"


def is_configured() -> bool:
    settings.load_dotenv()
    return all(os.environ.get(name) for name in (ENV_URL, ENV_KEY, ENV_MODEL))


def configured_model() -> str:
    settings.load_dotenv()
    return os.environ.get(ENV_MODEL, "").strip()


def call_model(system_prompt: str, user_prompt: str, timeout: int = 90) -> dict:
    """发一次 chat/completions 请求，返回 {"content": 文本, "model": 模型名}。"""
    settings.load_dotenv()
    url = os.environ.get(ENV_URL, "").strip()
    api_key = os.environ.get(ENV_KEY, "").strip()
    model = os.environ.get(ENV_MODEL, "").strip()
    if not (url and api_key and model):
        raise RuntimeError(
            "模型未配置：请在 .env 里设置 "
            f"{ENV_URL} / {ENV_KEY} / {ENV_MODEL}"
        )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
    }
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"模型接口返回 HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"无法连接模型接口: {exc.reason}") from exc

    try:
        data = json.loads(body)
        content = data["choices"][0]["message"]["content"]
        returned_model = data.get("model") or model
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"模型响应格式不对: {body[:300]}") from exc
    if isinstance(content, list):  # 有些兼容接口把内容拆成多段
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("模型返回了空内容")
    return {"content": content, "model": str(returned_model)}
