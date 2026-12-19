"""给数据库开一个 HTTP API（第 2 课）和一个本地审核页（第 7 课，模拟飞书卡片）。

启动后，浏览器或别的程序访问 http://127.0.0.1:8787/api/articles 就能拿到 JSON。
默认只监听 127.0.0.1：只有本机能访问，避免把本地数据暴露到局域网。

运行示例（在 hotspot-demo 目录下）：
    python -m app.api
"""

from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app import (
    actions,
    agent_cli,
    agent_drafts,
    agent_knowledge,
    automation,
    clean,
    db,
    job_queue,
    network,
    review,
    hotspot_sim,
)
from app.cards import review_card

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
ARTICLE_PATH = re.compile(r"^/api/articles/(\d+)$")
REVIEW_ACTION_PATH = re.compile(r"^/api/review/(\d+)$")
JOB_PATH = re.compile(r"^/api/jobs/(\d+)$")
JOB_RETRY_PATH = re.compile(r"^/api/jobs/(\d+)/retry$")
AGENT_DRAFT_PATH = "/api/agent/drafts"
REVIEW_HTML = Path(__file__).resolve().parent / "static" / "review.html"


def detail_view(article: dict) -> dict:
    """详情接口：当前还没有抓正文，先用 RSS 摘要兜底并标明来源。"""
    result = dict(article)
    if result.get("content"):
        result["content_source"] = "article_page"
    else:
        result["content"] = result.get("summary") or ""
        result["content_source"] = "rss_summary"
    return result


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "HotspotDemoAPI/0.3"

    def send_json(self, status_code: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status_code: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > 100_000:
            self.send_json(400, {"error": "invalid content length"})
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {"error": "invalid JSON"})
            return None
        if not isinstance(payload, dict):
            self.send_json(400, {"error": "JSON body must be an object"})
            return None
        return payload

    def do_GET(self) -> None:  # noqa: N802 — http.server 约定用这个名字
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        params = parse_qs(url.query)

        def text(name: str) -> str | None:
            values = params.get(name)
            return values[0] if values else None

        def number(name: str, default: int, low: int, high: int) -> int:
            raw = text(name)
            try:
                value = int(raw) if raw is not None else default
            except ValueError:
                value = default
            return max(low, min(high, value))

        if path in ("/", "/review"):
            try:
                self.send_html(200, REVIEW_HTML.read_text(encoding="utf-8"))
            except Exception as exc:
                self.send_json(500, {"error": "无法加载审核页", "detail": str(exc)})
            return

        conn = db.connect()
        try:
            if path == "/api/health":
                self.send_json(200, {"status": "ok"})
                return

            if path == "/api/network":
                state = db.get_network_state(conn, network.DEFAULT_PROFILE)
                self.send_json(200, state)
                return

            if path == "/api/jobs":
                items = job_queue.list_jobs(conn, limit=number("limit", 20, 1, 100))
                self.send_json(200, {"count": len(items), "items": items})
                return

            job_match = JOB_PATH.match(path)
            if job_match:
                job = job_queue.get_job(conn, int(job_match.group(1)))
                if job is None:
                    self.send_json(404, {"error": "job not found"})
                else:
                    self.send_json(200, {"ok": True, "job": job})
                return

            if path == "/api/dimensions":
                self.send_json(200, {"dimensions": clean.load_dimensions()})
                return

            if path == "/api/review/cards":
                items = [review_card(draft) for draft in db.list_drafts(conn)]
                self.send_json(
                    200,
                    {"reviewers": review.load_reviewers(), "items": items},
                )
                return

            match = ARTICLE_PATH.match(path)
            if match:
                article = db.get_article(conn, int(match.group(1)))
                if article is None:
                    self.send_json(404, {"error": "article not found"})
                else:
                    self.send_json(200, detail_view(article))
                return

            if path == "/api/articles":
                items = db.list_articles(
                    conn,
                    limit=number("limit", 10, 1, 50),
                    region=text("region"),
                    q=text("q"),
                )
                self.send_json(200, {"count": len(items), "items": items})
                return

            if path == "/api/agent/search":
                q = (text("q") or "").strip()
                limit = number("limit", 5, 1, 20)
                self.send_json(
                    200,
                    {
                        "query": q,
                        "articles": agent_cli.search_articles(conn, q, limit),
                        "knowledge": agent_knowledge.search_knowledge(conn, q, limit),
                    },
                )
                return

            if path == "/api/agent/knowledge/add":
                try:
                    row_id = agent_knowledge.add_knowledge(
                        conn,
                        text("title") or "",
                        text("content") or "",
                        source_name=text("source_name") or "",
                        source_url=text("url") or "",
                    )
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                else:
                    self.send_json(
                        200,
                        {
                            "ok": True,
                            "id": row_id,
                            "message": "已保存到 Agent 知识库",
                        },
                    )
                return

            if path == "/api/digest":
                hours = number("hours", 24, 1, 24 * 30)
                items = db.digest_articles(
                    conn,
                    hours=hours,
                    limit=number("limit", 20, 1, 50),
                    region=text("region"),
                    q=text("q"),
                )
                self.send_json(200, {"hours": hours, "count": len(items), "items": items})
                return

            self.send_json(
                404,
                {
                    "error": "not found",
                    "try": [
                        "/api/health",
                        "/review",
                        "/api/review/cards",
                        "/api/network",
                        "/api/jobs",
                        "/api/jobs/1",
                        "/api/jobs/ingest",
                        "/api/jobs/1/retry",
                        "/api/ingest",
                        "/api/agent/drafts",
                        "/api/dimensions",
                        "/api/articles?limit=3",
                        "/api/articles/1",
                        "/api/digest?hours=48",
                    ],
                },
            )
        except Exception as exc:  # 别让一个小错误把服务进程弄崩
            self.send_json(500, {"error": "internal server error", "detail": str(exc)})
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"

        if path == "/api/sim/hotspot-internal/chat/completions":
            payload = self.read_json_body()
            if payload is None:
                return
            try:
                result = hotspot_sim.chat_completion(payload)
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "模拟内网模型调用失败", "detail": str(exc)})
            else:
                self.send_json(200, result)
            return

        if path == "/api/agent/knowledge/add":
            payload = self.read_json_body()
            if payload is None:
                return
            conn = db.connect()
            try:
                row_id = agent_knowledge.add_knowledge(
                    conn,
                    str(payload.get("title") or ""),
                    str(payload.get("content") or ""),
                    source_name=str(payload.get("source_name") or ""),
                    source_url=str(payload.get("url") or ""),
                )
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            else:
                self.send_json(
                    200,
                    {"ok": True, "id": row_id, "message": "已保存到 Agent 知识库"},
                )
            finally:
                conn.close()
            return

        if path == "/api/agent/clean-internal":
            payload = self.read_json_body()
            if payload is None:
                return
            try:
                article_id = int(payload.get("article_id"))
            except (TypeError, ValueError):
                self.send_json(400, {"error": "article_id 必须是数字"})
                return
            conn = db.connect()
            try:
                network.require_profile(conn, "intranet")
                article = db.get_article(conn, article_id)
                if article is None:
                    raise LookupError(f"找不到 id={article_id} 的文章")
                if not (article.get("content") or "").strip():
                    raise ValueError("文章还没有正文，不能生成清洗草稿")
                current_draft = db.get_draft(conn, article_id)
                if current_draft is not None and db.has_commit(
                    conn, article_id, current_draft["draft_hash"]
                ):
                    raise ValueError("这篇文章当前草稿已经入库，Agent 不能直接覆盖")
                result = clean.clean_and_save(conn, article, "llm")
                host = self.headers.get("Host") or f"{DEFAULT_HOST}:{DEFAULT_PORT}"
                response = {
                    "ok": True,
                    "article_id": article_id,
                    "title": article["title"],
                    "draft_hash": result["draft_hash"],
                    "model": f"{result['model_alias']}/{result['model_version']}",
                    "review_required": True,
                    "review_url": f"http://{host}/review",
                    "message": "已用配置的内网模型生成待审核草稿，人工确认前不会入库。",
                }
            except network.NetworkBlockedError as exc:
                self.send_json(409, {"error": str(exc), "profile_required": "intranet"})
            except LookupError as exc:
                self.send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self.send_json(503, {"error": "内网模型调用失败", "detail": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "生成内网清洗草稿失败", "detail": str(exc)})
            else:
                self.send_json(200, response)
            finally:
                conn.close()
            return

        if path == "/api/automation/run":
            payload = self.read_json_body()
            if payload is None:
                return
            conn = db.connect()
            try:
                result = automation.run_full_collection(conn)
            except Exception as exc:
                self.send_json(
                    500,
                    {"ok": False, "error": "自动采集流程失败", "detail": str(exc)},
                )
            else:
                self.send_json(200, result)
            finally:
                conn.close()
            return

        if path == "/api/network/switch":
            payload = self.read_json_body()
            if payload is None:
                return
            target = str(payload.get("profile") or "").strip()
            if target not in ("public", "intranet"):
                self.send_json(400, {"error": "profile 只能是 public 或 intranet"})
                return
            conn = db.connect()
            try:
                result = network.switch_profile(conn, target)
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "网络切换失败", "detail": str(exc)})
            else:
                status = 200 if result["health_ok"] else 409
                self.send_json(status, {"ok": result["health_ok"], **result})
            finally:
                conn.close()
            return

        if path == AGENT_DRAFT_PATH:
            payload = self.read_json_body()
            if payload is None:
                return
            conn = db.connect()
            try:
                result = agent_drafts.save_agent_draft(conn, payload)
                host = self.headers.get("Host") or f"{DEFAULT_HOST}:{DEFAULT_PORT}"
                result["review_url"] = f"http://{host}/review"
            except LookupError as exc:
                self.send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self.send_json(
                    400,
                    {
                        "error": str(exc),
                        "allowed_dimensions": agent_drafts.allowed_dimensions(),
                    },
                )
            except Exception as exc:
                self.send_json(500, {"error": "保存 Agent 草稿失败", "detail": str(exc)})
            else:
                self.send_json(200, {"ok": True, **result})
            finally:
                conn.close()
            return

        retry_match = JOB_RETRY_PATH.match(path)
        if retry_match:
            payload = self.read_json_body()
            if payload is None:
                return
            conn = db.connect()
            try:
                job = job_queue.retry_job(conn, int(retry_match.group(1)))
            except ValueError as exc:
                self.send_json(409, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "任务重试失败", "detail": str(exc)})
            else:
                if job is None:
                    self.send_json(404, {"error": "job not found"})
                else:
                    self.send_json(202, {"ok": True, "message": "任务已重新排队", "job": job})
            finally:
                conn.close()
            return

        if path == "/api/jobs/ingest":
            payload = self.read_json_body()
            if payload is None:
                return
            link = str(payload.get("url") or "").strip()
            if not link:
                self.send_json(400, {"error": "缺少 url"})
                return
            source = str(payload.get("source") or "本地模拟群").strip() or "本地模拟群"
            conn = db.connect()
            try:
                job = job_queue.enqueue_job(conn, link, source=source)
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "任务入队失败", "detail": str(exc)})
            else:
                self.send_json(202, {"ok": True, "message": "已入队，后台 worker 会处理", "job": job})
            finally:
                conn.close()
            return

        if path == "/api/ingest":
            payload = self.read_json_body()
            if payload is None:
                return
            link = str(payload.get("url") or "").strip()
            if not link:
                self.send_json(400, {"error": "缺少 url"})
                return
            source = str(payload.get("source") or "本地模拟群").strip() or "本地模拟群"
            conn = db.connect()
            try:
                result = automation.submit_url_with_network(conn, link, source=source)
            except network.NetworkBlockedError as exc:
                self.send_json(409, {"error": str(exc)})
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self.send_json(503, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": "抓取或清洗失败", "detail": str(exc)})
            else:
                self.send_json(200, {"ok": True, **result})
            finally:
                conn.close()
            return

        match = REVIEW_ACTION_PATH.match(path)
        if not match:
            self.send_json(404, {"error": "not found"})
            return

        payload = self.read_json_body()
        if payload is None:
            return

        action = str(payload.get("action") or "").strip().lower()
        draft_hash = str(payload.get("draft_hash") or "").strip()
        reviewer = str(payload.get("reviewer") or "").strip()
        reason_raw = payload.get("reason")
        reason = str(reason_raw).strip() if reason_raw else None
        if action not in ("approve", "reject") or not draft_hash or not reviewer:
            self.send_json(400, {"error": "缺少 action / draft_hash / reviewer"})
            return

        article_id = int(match.group(1))
        conn = db.connect()
        try:
            if action == "approve":
                result = actions.approve_and_publish(
                    conn, article_id, draft_hash, reviewer, reason
                )
            else:
                result = actions.reject_draft(
                    conn, article_id, draft_hash, reviewer, reason
                )
            self.send_json(
                200,
                {
                    "ok": True,
                    "action": "approved" if action == "approve" else "rejected",
                    **result,
                },
            )
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except LookupError as exc:
            self.send_json(404, {"error": str(exc)})
        except ValueError as exc:
            self.send_json(409, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": "internal server error", "detail": str(exc)})
        finally:
            conn.close()

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[api] {self.address_string()} - {fmt % args}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="启动热点查询 HTTP API 和本地审核页")
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址，默认只允许本机访问")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="端口，默认 8787")
    args = parser.parse_args()

    conn = db.connect()
    db.init_db(conn)
    conn.close()

    server = ThreadingHTTPServer((args.host, args.port), ApiHandler)
    print(f"热点 API 已启动：http://{args.host}:{args.port}", flush=True)
    print(f"审核页（本地模拟飞书卡片）：http://{args.host}:{args.port}/review", flush=True)
    print(f"试一试：http://{args.host}:{args.port}/api/articles?limit=3", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
