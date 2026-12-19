"""飞书机器人的业务逻辑（不依赖飞书 SDK，方便本地测试）。

真实飞书适配器（app/feishu_bot.py）会把事件解析后调用这里。
"""

from __future__ import annotations

import json
import re

from app import actions, automation, cards, db, job_queue, network, review
from app.feishu_cards import build_review_card

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.I)
TRAILING_PUNCTUATION = ".,;:!?)]}，。；：！？）】》」』、"


def extract_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in URL_PATTERN.findall(text or ""):
        url = match.rstrip(TRAILING_PUNCTUATION)
        if url and url not in urls:
            urls.append(url)
    return urls


def parse_text_content(content: object) -> str:
    """飞书文本消息的 content 是 JSON 字符串：{"text":"..."}。"""
    if isinstance(content, dict):
        data = content
    else:
        try:
            data = json.loads(str(content or "") or "{}")
        except json.JSONDecodeError:
            return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("text") or "")


def card_for_article(conn, article_id: int) -> dict | None:
    for draft in db.list_drafts(conn, limit=1000):
        if draft["article_id"] == article_id:
            return cards.review_card(draft)
    return None


def handle_message_text(conn, text: str, source: str = "飞书群") -> dict:
    """处理一条群消息：提取一个 URL，采集并生成飞书审核卡片。"""
    urls = extract_urls(text)
    if not urls:
        return {
            "reply_text": "请在消息里带上一个文章链接，例如：https://example.com/article（群里需要 @ 机器人）"
        }
    if len(urls) > 1:
        return {"reply_text": "一次只提交一个链接，请分开发送。"}

    try:
        result = automation.submit_url_with_network(conn, urls[0], source=source)
    except ValueError as exc:
        return {"reply_text": f"提交失败：{exc}"}
    except (RuntimeError, network.NetworkBlockedError) as exc:
        return {"reply_text": f"提交失败：{exc}"}

    card = card_for_article(conn, result["article_id"])
    if card is None:
        return {"reply_text": "草稿已生成，但没找到卡片数据。"}
    response = {
        "article_id": result["article_id"],
        "draft_hash": result["draft_hash"],
        "card": build_review_card(card),
        "model": result.get("model"),
    }
    if result.get("existing"):
        response["reply_text"] = "这个链接已经有草稿，下面是当前卡片。"
    return response


def enqueue_message_text(
    conn,
    text: str,
    source: str = "飞书群",
    chat_id: str | None = None,
) -> dict:
    """飞书链接入口：只入方案 B 队列，等 worker 完成后由通知线程发卡片。"""
    urls = extract_urls(text)
    if not urls:
        return {"reply_text": "请在消息里带上一篇文章链接。"}
    if len(urls) > 1:
        return {"reply_text": "一次只提交一个链接，请分开发送。"}
    try:
        job = job_queue.enqueue_job(conn, urls[0], source=source)
    except ValueError as exc:
        return {"reply_text": f"提交失败：{exc}"}
    if chat_id:
        job_queue.add_job_notification(conn, job["id"], chat_id)
    if job.get("reused"):
        reply = (
            f"这个链接已有排队或执行中的后台任务 #{job['id']}，"
            "完成后会把审核卡片发到本会话。"
        )
    else:
        reply = (
            f"已加入后台队列，任务 #{job['id']}。"
            "worker 会在后台抓取正文并清洗，完成后会把审核卡片发到本会话。"
        )
    return {
        "reply_text": reply,
        "job_id": job["id"],
        "reused": bool(job.get("reused")),
        "job": job,
    }


def handle_card_action(conn, operator_open_id: str, value: object) -> dict:
    """处理飞书卡片按钮点击：确认入库或拒绝。"""
    if operator_open_id not in review.load_feishu_reviewers():
        raise PermissionError("你不在飞书审核人白名单里")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("按钮数据格式不对") from exc
    if not isinstance(value, dict):
        raise ValueError("按钮数据格式不对")

    action = str(value.get("action") or "").strip()
    try:
        article_id = int(value.get("article_id"))
    except (TypeError, ValueError) as exc:
        raise ValueError("缺少文章编号") from exc
    draft_hash = str(value.get("draft_hash") or "").strip()
    if not draft_hash:
        raise ValueError("缺少草稿指纹")

    if action == "approve":
        result = actions.approve_and_publish(
            conn, article_id, draft_hash, operator_open_id
        )
        if result.get("already_committed"):
            message = "这一版草稿已经入库了"
        else:
            message = "已确认入库"
            if result.get("commit_sha"):
                message += f"，commit {result['commit_sha'][:12]}"
            if result.get("pushed"):
                message += "，已推送到远端"
        action_name = "approved"
    elif action == "reject":
        result = actions.reject_draft(
            conn, article_id, draft_hash, operator_open_id
        )
        message = "已经拒绝过了" if result.get("already_rejected") else "已拒绝"
        action_name = "rejected"
    else:
        raise ValueError("未知操作")

    card = card_for_article(conn, article_id)
    return {
        "ok": True,
        "action": action_name,
        "message": message,
        "card": build_review_card(card) if card is not None else None,
        **result,
    }
