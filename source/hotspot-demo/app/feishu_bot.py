"""真实飞书机器人适配器：长连接接事件，调用 app/bot.py 的业务逻辑。

运行前在 .env 里配置：
    HOTSPOT_FEISHU_APP_ID
    HOTSPOT_FEISHU_APP_SECRET
    HOTSPOT_FEISHU_CHAT_ID            可选，限定只接受这个会话（测试群或单聊）的消息
    HOTSPOT_FEISHU_REVIEWER_OPEN_IDS  审核人 open_id，逗号分隔（也可写到 config/reviewers.json）

单聊测试需要在飞书开放平台开通应用权限：
    im:message.p2p_msg:readonly（读取用户发给机器人的单聊消息）

启动：
    .venv\\Scripts\\python.exe -m app.feishu_bot
"""

from __future__ import annotations

import json
import os
import threading
import time

import lark_oapi as lark
from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTriggerResponse,
)

from app import bot, db, dsh_agent_bridge, job_queue, review, settings
from app.feishu_cards import build_review_card


def _attr(obj, *names):
    current = obj
    for name in names:
        if current is None:
            return None
        current = getattr(current, name, None)
    return current


class FeishuBot:
    def __init__(self, app_id: str | None = None, app_secret: str | None = None, client=None):
        settings.load_dotenv()
        self.app_id = (app_id or os.environ.get("HOTSPOT_FEISHU_APP_ID", "")).strip()
        self.app_secret = (
            app_secret or os.environ.get("HOTSPOT_FEISHU_APP_SECRET", "")
        ).strip()
        self.chat_filter = os.environ.get("HOTSPOT_FEISHU_CHAT_ID", "").strip()
        self._notifier_started = False
        self._client = client
        if self._client is None and self.app_id and self.app_secret:
            self._client = (
                lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self.app_secret)
                .build()
            )

    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def build_event_handler(self):
        return (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self.on_message_event)
            .register_p2_card_action_trigger(self.on_card_action_event)
            .build()
        )

    def on_message_event(self, data) -> None:
        try:
            event_id = _attr(data, "header", "event_id") or ""
            sender = _attr(data, "event", "sender")
            sender_type = _attr(sender, "sender_type") or ""
            sender_open_id = _attr(sender, "sender_id", "open_id") or ""
            message = _attr(data, "event", "message")
            message_id = _attr(message, "message_id") or ""
            chat_id = _attr(message, "chat_id") or ""
            message_type = _attr(message, "message_type") or ""
            content = _attr(message, "content") or ""

            if sender_type != "user" or not chat_id:
                return
            if message_type != "text":
                return
            if self.chat_filter and chat_id != self.chat_filter:
                return

            text = bot.parse_text_content(content)
            if not event_id:
                event_id = message_id or f"msg-{time.time_ns()}"
            conn = db.connect()
            db.init_db(conn)
            try:
                inserted = db.save_event_once(
                    conn,
                    event_id,
                    "feishu",
                    "message",
                    chat_id=chat_id,
                    user_id=sender_open_id,
                    message_id=message_id,
                    text=text,
                )
            finally:
                conn.close()
            if not inserted:
                return
            print(
                f"[feishu] 收到消息 event={event_id} chat={chat_id} "
                f"user={sender_open_id}: {text[:100]}",
                flush=True,
            )
            threading.Thread(
                target=self._process_message_event,
                args=(event_id, chat_id, text),
                daemon=True,
            ).start()
        except Exception as exc:
            print(f"[feishu] 解析消息事件失败：{type(exc).__name__}: {exc}", flush=True)

    def _process_message_event(self, event_id: str, chat_id: str, text: str) -> None:
        conn = db.connect()
        try:
            # 没有链接的消息交给 DSH Agent 做真正的模型回复（同一飞书会话延续
            # 上下文）；带链接的消息进入方案 B 队列，由 worker 在后台执行，
            # 完成后通知线程把审核卡片发回本会话。
            if not bot.extract_urls(text):
                try:
                    reply = dsh_agent_bridge.ask(
                        chat_id,
                        text,
                        context=dsh_agent_bridge.contextual_snapshot(conn),
                    )
                except dsh_agent_bridge.AgentBridgeError as exc:
                    print(f"[feishu] DSH Agent 回复失败：{exc}", flush=True)
                    self.send_text(
                        chat_id,
                        "抱歉，Agent 思考服务暂时不可用，请稍后再试。"
                        "我这边会把错误记到日志里。",
                    )
                    db.update_event(conn, event_id, "failed", str(exc)[:500])
                    return
                self.send_text(chat_id, reply)
                db.update_event(conn, event_id, "processed")
                return
            result = bot.enqueue_message_text(
                conn, text, source="飞书群", chat_id=chat_id
            )
            if result.get("reply_text"):
                self.send_text(chat_id, result["reply_text"])
            if result.get("job_id"):
                print(
                    f"[feishu] 已入队 job #{result['job_id']} chat={chat_id} "
                    f"reused={bool(result.get('reused'))}",
                    flush=True,
                )
            db.update_event(conn, event_id, "processed")
        except Exception as exc:
            db.update_event(
                conn, event_id, "failed", f"{type(exc).__name__}: {exc}"
            )
            print(f"[feishu] 处理消息失败：{type(exc).__name__}: {exc}", flush=True)
            try:
                self.send_text(chat_id, f"处理失败：{type(exc).__name__}: {exc}")
            except Exception:
                pass
        finally:
            conn.close()

    def send_text(self, chat_id: str, text: str):
        return self._send_message(chat_id, "text", {"text": text})

    def send_card(self, chat_id: str, card: dict):
        return self._send_message(chat_id, "interactive", card)

    def _send_message(self, chat_id: str, msg_type: str, content: dict):
        if self._client is None:
            raise RuntimeError("飞书客户端未初始化")
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type(msg_type)
                .content(json.dumps(content, ensure_ascii=False))
                .build()
            )
            .build()
        )
        response = self._client.im.v1.message.create(request)
        if not response.success():
            print(
                f"[feishu] 发送 {msg_type} 失败 code={response.code} msg={response.msg}",
                flush=True,
            )
        return response

    @staticmethod
    def _toast(kind: str, content: str) -> P2CardActionTriggerResponse:
        return P2CardActionTriggerResponse(
            {"toast": {"type": kind, "content": content}}
        )

    def on_card_action_event(self, data) -> P2CardActionTriggerResponse:
        try:
            event_id = _attr(data, "header", "event_id") or f"card-{time.time_ns()}"
            operator_open_id = (
                _attr(data, "event", "operator", "open_id") or ""
            )
            value = _attr(data, "event", "action", "value")
            chat_id = _attr(data, "event", "context", "open_chat_id") or ""

            if operator_open_id not in review.load_feishu_reviewers():
                return self._toast("error", "你不在飞书审核人白名单里")

            conn = db.connect()
            db.init_db(conn)
            try:
                db.save_event_once(
                    conn,
                    event_id,
                    "feishu",
                    "card_action",
                    chat_id=chat_id,
                    user_id=operator_open_id,
                    text=json.dumps(value, ensure_ascii=False)
                    if isinstance(value, dict)
                    else str(value),
                )
                try:
                    result = bot.handle_card_action(conn, operator_open_id, value)
                except Exception as exc:
                    db.update_event(
                        conn, event_id, "failed", f"{type(exc).__name__}: {exc}"
                    )
                    raise
                db.update_event(conn, event_id, "processed")
            finally:
                conn.close()

            if chat_id and result.get("card"):
                threading.Thread(
                    target=self._send_card_safely,
                    args=(chat_id, result["card"]),
                    daemon=True,
                ).start()
            return self._toast("success", result.get("message") or "操作成功")
        except PermissionError as exc:
            return self._toast("error", str(exc))
        except (LookupError, ValueError) as exc:
            return self._toast("error", str(exc))
        except Exception as exc:
            print(
                f"[feishu] 处理卡片回调失败：{type(exc).__name__}: {exc}",
                flush=True,
            )
            return self._toast("error", f"处理失败：{type(exc).__name__}")

    def _send_card_safely(self, chat_id: str, card: dict) -> None:
        try:
            self.send_card(chat_id, card)
        except Exception as exc:
            print(f"[feishu] 发送更新卡片失败：{type(exc).__name__}: {exc}", flush=True)

    def _start_notifier(self) -> None:
        if self._notifier_started:
            return
        self._notifier_started = True
        threading.Thread(
            target=self._notification_loop,
            name="feishu-job-notifier",
            daemon=True,
        ).start()

    def _notification_loop(self) -> None:
        while True:
            try:
                self.process_pending_notifications()
            except Exception as exc:
                print(
                    f"[feishu] 任务通知轮询失败：{type(exc).__name__}: {exc}",
                    flush=True,
                )
            time.sleep(1.0)

    def process_pending_notifications(self) -> int:
        """把已经终态的队列任务通知回原飞书会话。

        通知记录保存在 job_notifications 表里：机器人暂时离线也没关系，
        下次启动后会补发尚未发送的完成卡片/失败消息。
        """
        conn = db.connect()
        sent = 0
        try:
            db.init_db(conn)
            for row in job_queue.pending_job_notifications(conn):
                try:
                    response = self._send_job_notification(conn, row)
                    ok = bool(response.success()) if response is not None else False
                    if ok:
                        job_queue.mark_job_notification_sent(
                            conn, row["notification_id"]
                        )
                        sent += 1
                except Exception as exc:
                    print(
                        f"[feishu] 发送任务 #{row['job_id']} 通知失败："
                        f"{type(exc).__name__}: {exc}",
                        flush=True,
                    )
        finally:
            conn.close()
        return sent

    def _send_job_notification(self, conn, row: dict):
        chat_id = row["chat_id"]
        job_id = row["job_id"]
        status = row["job_status"]
        if status == "done":
            article_id = row.get("article_id")
            card = bot.card_for_article(conn, article_id) if article_id else None
            if card is None:
                return self.send_text(
                    chat_id,
                    f"后台任务 #{job_id} 已完成，但没找到审核卡片；"
                    "请打开 http://127.0.0.1:8787/review 查看。",
                )
            return self.send_card(chat_id, build_review_card(card))

        reason = str(row.get("job_error") or row.get("job_stage") or "").strip()
        status_text = "失败" if status == "failed" else "状态不确定"
        text = f"后台任务 #{job_id} {status_text}。"
        if reason:
            text += f"原因：{reason[:300]}。"
        if status == "uncertain":
            text += "请先恢复网络 profile，再到审核页重试。"
        else:
            text += "可以在审核页查看并重试。"
        return self.send_text(chat_id, text)

    def start(self) -> int:
        if not self.configured():
            print(
                "缺少 HOTSPOT_FEISHU_APP_ID / HOTSPOT_FEISHU_APP_SECRET，"
                "请先在 .env 里填好。",
                flush=True,
            )
            return 1
        print("飞书长连接启动中……", flush=True)
        if not self.chat_filter:
            print(
                "提示：没有设置 HOTSPOT_FEISHU_CHAT_ID，会接受机器人群里的 @ 消息和单聊消息。",
                flush=True,
            )
        if not review.load_feishu_reviewers():
            print(
                "提示：还没有飞书审核人 open_id；卡片上的按钮点击会被拒绝。"
                "请把 open_id 填进 config/reviewers.json 或 "
                "HOTSPOT_FEISHU_REVIEWER_OPEN_IDS。",
                flush=True,
            )
        self._start_notifier()
        event_handler = self.build_event_handler()
        ws_client = lark.ws.Client(
            self.app_id,
            self.app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
        )
        ws_client.start()
        return 0


def main() -> int:
    settings.load_dotenv()
    if not (
        os.environ.get("HOTSPOT_FEISHU_APP_ID")
        and os.environ.get("HOTSPOT_FEISHU_APP_SECRET")
    ):
        print(
            "缺少 HOTSPOT_FEISHU_APP_ID / HOTSPOT_FEISHU_APP_SECRET。\n"
            "先在 .env 里填好，再运行：.venv\\Scripts\\python.exe -m app.feishu_bot",
            flush=True,
        )
        return 1
    FeishuBot().start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
