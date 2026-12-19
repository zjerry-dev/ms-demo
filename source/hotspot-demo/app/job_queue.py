"""方案 B：链接采集的持久化任务队列。

Agent / 页面只负责把 URL 入队（enqueue），独立的 app.worker 进程领取任务，
按阶段切网、抓取、清洗。状态都在 SQLite 的 ingest_jobs 表里，页面关闭或
worker 重启不会丢任务。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from app import ingest

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("done", "failed", "uncertain")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decorate(row) -> dict:
    job = dict(row)
    raw = job.get("result_json")
    try:
        job["result"] = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        job["result"] = None
    return job


def enqueue_job(conn, url: str, source: str = "本地模拟群") -> dict:
    """校验 URL 并入队；同一 URL 已有活跃任务时直接复用那个任务。"""
    _raw, normalized = ingest.validate_url(url)
    active = conn.execute(
        """
        SELECT * FROM ingest_jobs
        WHERE url = ? AND status IN ('queued', 'running')
        ORDER BY id DESC LIMIT 1
        """,
        (normalized,),
    ).fetchone()
    if active is not None:
        job = _decorate(active)
        job["reused"] = True
        return job

    now = _now()
    cur = conn.execute(
        """
        INSERT INTO ingest_jobs
            (url, source, status, stage, attempts, created_at, updated_at)
        VALUES (?, ?, 'queued', 'queued', 0, ?, ?)
        """,
        (normalized, source, now, now),
    )
    conn.commit()
    job = get_job(conn, cur.lastrowid)
    if job is None:
        raise RuntimeError("任务入队失败")
    job["reused"] = False
    return job


def get_job(conn, job_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM ingest_jobs WHERE id = ?", (job_id,)).fetchone()
    return _decorate(row) if row is not None else None


def list_jobs(conn, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM ingest_jobs ORDER BY id DESC LIMIT ?", (int(limit),)
    ).fetchall()
    return [_decorate(row) for row in rows]


def claim_next_job(conn) -> dict | None:
    """原子领取最早排队的任务，并标记为 running。"""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT id FROM ingest_jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        now = _now()
        conn.execute(
            """
            UPDATE ingest_jobs
            SET status = 'running', stage = 'claimed', attempts = attempts + 1,
                started_at = COALESCE(started_at, ?), updated_at = ?, error = NULL
            WHERE id = ? AND status = 'queued'
            """,
            (now, now, row["id"]),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_job(conn, row["id"])


def requeue_interrupted_jobs(conn) -> int:
    """worker 启动时把上次崩溃留下的 running 任务放回队列。"""
    cur = conn.execute(
        """
        UPDATE ingest_jobs
        SET status = 'queued', stage = 'requeued', updated_at = ?
        WHERE status = 'running'
        """,
        (_now(),),
    )
    conn.commit()
    return cur.rowcount


def update_job_stage(conn, job_id: int, stage: str) -> None:
    conn.execute(
        """
        UPDATE ingest_jobs SET stage = ?, updated_at = ?
        WHERE id = ? AND status = 'running'
        """,
        (stage, _now(), job_id),
    )
    conn.commit()


def complete_job(conn, job_id: int, result: dict) -> None:
    now = _now()
    conn.execute(
        """
        UPDATE ingest_jobs
        SET status = 'done', stage = 'done', article_id = ?, draft_hash = ?,
            result_json = ?, error = NULL, updated_at = ?, finished_at = ?
        WHERE id = ?
        """,
        (
            result.get("article_id"),
            result.get("draft_hash"),
            json.dumps(result, ensure_ascii=False),
            now,
            now,
            job_id,
        ),
    )
    conn.commit()


def fail_job(conn, job_id: int, status: str, error: str) -> None:
    if status not in ("failed", "uncertain"):
        raise ValueError("status 只能是 failed 或 uncertain")
    now = _now()
    conn.execute(
        """
        UPDATE ingest_jobs
        SET status = ?, stage = ?, error = ?, updated_at = ?, finished_at = ?
        WHERE id = ?
        """,
        (status, status, str(error)[:1000], now, now, job_id),
    )
    conn.commit()


def add_job_notification(conn, job_id: int, chat_id: str) -> None:
    """Remember that a Feishu chat expects the final result of this job."""
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO job_notifications (job_id, chat_id, created_at)
        VALUES (?, ?, ?)
        """,
        (int(job_id), chat_id, _now()),
    )
    conn.commit()


def pending_job_notifications(conn, limit: int = 20) -> list[dict]:
    """Terminal jobs with an unread Feishu notification target."""
    rows = conn.execute(
        """
        SELECT n.id AS notification_id, n.job_id, n.chat_id,
               j.status AS job_status, j.stage AS job_stage,
               j.article_id, j.draft_hash, j.error AS job_error
        FROM job_notifications n
        JOIN ingest_jobs j ON j.id = n.job_id
        WHERE n.sent_at IS NULL
          AND j.status IN ('done', 'failed', 'uncertain')
        ORDER BY n.id
        LIMIT ?
        """,
        (int(limit),),
    ).fetchall()
    return [dict(row) for row in rows]


def mark_job_notification_sent(
    conn, notification_id: int, error: str | None = None
) -> None:
    conn.execute(
        "UPDATE job_notifications SET sent_at = ?, error = ? WHERE id = ?",
        (_now(), (str(error)[:1000] if error else None), int(notification_id)),
    )
    conn.commit()


def retry_job(conn, job_id: int) -> dict | None:
    """把 failed/uncertain 的任务重新排队；已处理的部分会在工作中复用。"""
    row = conn.execute(
        "SELECT status FROM ingest_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    if row is None:
        return None
    if row["status"] not in ("failed", "uncertain"):
        raise ValueError("只有 failed 或 uncertain 的任务可以重试")
    conn.execute(
        """
        UPDATE ingest_jobs
        SET status = 'queued', stage = 'queued', error = NULL, result_json = NULL,
            article_id = NULL, draft_hash = NULL, finished_at = NULL, updated_at = ?
        WHERE id = ? AND status IN ('failed', 'uncertain')
        """,
        (_now(), job_id),
    )
    # Tell the original Feishu chat again once the retried job reaches a
    # terminal state.
    conn.execute(
        "UPDATE job_notifications SET sent_at = NULL, error = NULL WHERE job_id = ?",
        (job_id,),
    )
    conn.commit()
    return get_job(conn, job_id)
