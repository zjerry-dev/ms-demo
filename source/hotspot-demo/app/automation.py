"""自动采集与链接提交的网络编排：自动切换公开/内网，再生成待审核草稿。

安全边界：
- 自动流程只生成待审核草稿，不自动审核、拒绝或提交入库；
- 网络 profile 必须是确定状态；健康检查失败会停在 uncertain；
- 抓取和正文阶段用 public，清洗阶段必须回到 intranet。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from app import clean, collect, content, db, ingest, network


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_full_collection(
    conn,
    *,
    rss_max_items: int = 3,
    rss_timeout: int = 10,
    content_limit: int = 20,
    content_timeout: int = 15,
    content_delay: float = 0.2,
    clean_limit: int = 20,
) -> dict:
    """执行一次自动采集；返回可直接交给 Agent 的 JSON 报告。"""
    started_at = _now()
    initial_profile = network.current_profile(conn)
    report: dict = {
        "ok": False,
        "started_at": started_at,
        "finished_at": None,
        "initial_profile": initial_profile,
        "final_profile": initial_profile,
        "network_events": [],
        "collection": None,
        "content": None,
        "cleaning": None,
        "review_required": True,
        "review_path": "/review",
        "stopped_reason": None,
    }

    def finish(ok: bool = False, reason: str | None = None) -> dict:
        report["ok"] = ok
        report["stopped_reason"] = reason
        report["final_profile"] = network.current_profile(conn)
        report["finished_at"] = _now()
        return report

    if initial_profile == "uncertain":
        return finish(False, "网络状态是 uncertain，已停止，未做任何抓取或清洗")

    # 1) 公开网络阶段：抓 RSS 和正文
    if initial_profile != "public":
        try:
            event = network.switch_profile(conn, "public")
        except Exception as exc:
            return finish(False, f"切换到 public 失败：{type(exc).__name__}: {exc}")
        report["network_events"].append(event)
        if not event["health_ok"]:
            return finish(False, f"public 健康检查失败：{event['detail']}")

    try:
        collection = collect.collect_enabled(
            conn, max_items=rss_max_items, timeout=rss_timeout
        )
    except Exception as exc:
        return finish(False, f"RSS 采集失败：{type(exc).__name__}: {exc}")
    for item in collection["new"]:
        row = db.get_article_by_url(conn, item["url"])
        if row is not None:
            item["article_id"] = row["id"]
    report["collection"] = collection

    try:
        report["content"] = content.fetch_missing_content(
            conn,
            limit=content_limit,
            timeout=content_timeout,
            delay=content_delay,
        )
    except Exception as exc:
        # 正文抓取是尽力而为；只要还能进内网，就继续清洗已有正文。
        report["content"] = {
            "checked": 0,
            "ok": [],
            "failed": [{"error": f"{type(exc).__name__}: {exc}"}],
        }

    # 2) 内网阶段：调用内网模型清洗；不自动审核或提交
    try:
        event = network.switch_profile(conn, "intranet")
    except Exception as exc:
        return finish(False, f"切换到 intranet 失败：{type(exc).__name__}: {exc}")
    report["network_events"].append(event)
    if not event["health_ok"]:
        return finish(False, f"intranet 健康检查失败：{event['detail']}")

    candidates = db.articles_needing_clean(conn, limit=max(clean_limit, 1))
    cleaning = {
        "candidates": len(candidates),
        "ok": [],
        "failed": [],
        "skipped_committed": [],
    }
    for article in candidates[: clean_limit]:
        current_draft = db.get_draft(conn, article["id"])
        if current_draft is not None and db.has_commit(
            conn, article["id"], current_draft["draft_hash"]
        ):
            cleaning["skipped_committed"].append(
                {"article_id": article["id"], "title": article["title"]}
            )
            continue
        try:
            result = clean.clean_and_save(conn, article, "llm")
        except Exception as exc:
            cleaning["failed"].append(
                {
                    "article_id": article["id"],
                    "title": article["title"],
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                }
            )
            continue
        cleaning["ok"].append(
            {
                "article_id": article["id"],
                "title": article["title"],
                "draft_hash": result["draft_hash"],
                "model": f"{result['model_alias']}/{result['model_version']}",
            }
        )
    report["cleaning"] = cleaning

    return finish(True, None)


def submit_url_with_network(
    conn,
    url: str,
    *,
    source: str = "本地模拟群",
    timeout: int = 20,
    on_stage: Callable[[str], None] | None = None,
    sim_fail_stage: str | None = None,
) -> dict:
    """提交一个文章链接，自动完成 public → 抓取 → intranet → 清洗。

    sim_fail_stage 只用于本地故障演练，可取 switch_public / fetch /
    switch_intranet / clean；正常运行时保持 None。
    """
    def notify(stage: str) -> None:
        if on_stage is not None:
            on_stage(stage)

    _raw_url, normalized_url = ingest.validate_url(url)
    initial_profile = network.current_profile(conn)
    if initial_profile == "uncertain":
        raise network.NetworkBlockedError(
            "网络状态是 uncertain，已暂停提交链接；请先恢复网络 profile"
        )

    article = db.get_article_by_url(conn, normalized_url)
    article_existed = article is not None
    needs_public = article is None or not (article.get("content") or "").strip()
    events: list[dict] = []

    if needs_public:
        if network.current_profile(conn) != "public":
            notify("switching_public")
            event = network.switch_profile(
                conn, "public", simulate_failure=(sim_fail_stage == "switch_public")
            )
            events.append(event)
            if not event["health_ok"]:
                if sim_fail_stage == "switch_public":
                    raise RuntimeError(f"故障注入：切换到 public 失败（{event['detail']}）")
                raise RuntimeError(f"自动切换到 public 失败：{event['detail']}")
        notify("fetching_public")
        try:
            if sim_fail_stage == "fetch":
                raise RuntimeError("故障注入：抓取正文失败")
            ingest.fetch_article_for_url(conn, url, source=source, timeout=timeout)
        except Exception:
            # 抓取失败也尽量切回内网，避免停在公网状态。
            if network.current_profile(conn) != "intranet":
                try:
                    events.append(network.switch_profile(conn, "intranet"))
                except Exception:
                    pass
            raise

    if network.current_profile(conn) != "intranet":
        notify("switching_intranet")
        event = network.switch_profile(
            conn, "intranet", simulate_failure=(sim_fail_stage == "switch_intranet")
        )
        events.append(event)
        if not event["health_ok"]:
            if sim_fail_stage == "switch_intranet":
                raise RuntimeError(f"故障注入：切换到 intranet 失败（{event['detail']}）")
            raise RuntimeError(f"自动切换到 intranet 失败：{event['detail']}")

    # 文章此时已有正文；ingest_url 不会重新抓取，只会在需要时清洗。
    notify("cleaning_intranet")
    if sim_fail_stage == "clean":
        raise RuntimeError("故障注入：内网清洗失败")
    result = ingest.ingest_url(conn, url, source=source, timeout=timeout)
    result = dict(result)
    result["article_existed"] = article_existed
    result["network"] = {
        "initial_profile": initial_profile,
        "final_profile": network.current_profile(conn),
        "events": events,
    }
    return result
