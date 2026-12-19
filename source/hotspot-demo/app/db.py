"""SQLite 数据库：建表、保存文章、按条件查询文章。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

# __file__ 是 app/db.py；往上两级就是项目根目录 hotspot-demo/
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "hotspot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT NOT NULL UNIQUE,       -- 文章链接，唯一，用来去重
    title        TEXT NOT NULL,
    source       TEXT,                       -- 来源名称，例如“量子位”
    region       TEXT,                       -- domestic / international
    summary      TEXT,                       -- RSS 自带的摘要（可能带 HTML）
    content      TEXT,                       -- 文章正文（第 3 课从网页里抽出来）
    content_hash TEXT,                       -- 正文的 sha256，用来识别内容是否变过
    published_at TEXT,                       -- 发布时间（先按 RSS 原文保存）
    fetched_at   TEXT NOT NULL               -- 我们抓到它的时间（UTC）
);

CREATE TABLE IF NOT EXISTS drafts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id    INTEGER NOT NULL UNIQUE,   -- 一篇文章对应一份当前草稿
    title         TEXT NOT NULL,
    summary       TEXT NOT NULL,
    tags_json     TEXT NOT NULL,             -- JSON 数组，例如 ["算力","液冷"]
    dimension     TEXT NOT NULL,             -- 行业库维度（目前是占位，等正式维度表）
    body          TEXT NOT NULL,             -- 清洗后的 Markdown 正文
    draft_hash    TEXT NOT NULL,             -- 草稿内容指纹（审核/提交时绑定它）
    content_hash  TEXT,                      -- 清洗时原文的 content_hash
    model_alias   TEXT,                      -- 用的模型，例如 mock / deepseek-chat
    model_version TEXT,                      -- 模型返回的版本名
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id  INTEGER NOT NULL,
    draft_hash  TEXT NOT NULL,               -- 这次审核针对哪一版草稿
    action      TEXT NOT NULL,               -- approved / rejected
    reviewer    TEXT NOT NULL,               -- 本地 demo 是审核人名字；接飞书后换成 open_id
    reason      TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id  INTEGER NOT NULL,
    content_id  TEXT NOT NULL,               -- 按规范化 URL 算出来的稳定内容 ID
    draft_hash  TEXT NOT NULL,               -- 这次提交的是哪一版草稿
    commit_sha  TEXT NOT NULL,
    file_path   TEXT NOT NULL,               -- 相对知识库仓库的路径
    created_at  TEXT NOT NULL,
    UNIQUE(article_id, draft_hash)
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT NOT NULL UNIQUE,        -- 飞书事件 ID，用来幂等
    source      TEXT NOT NULL,               -- feishu
    action      TEXT NOT NULL,               -- message / card_action
    chat_id     TEXT,
    user_id     TEXT,
    message_id  TEXT,
    text        TEXT,
    status      TEXT NOT NULL DEFAULT 'received',
    error       TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS network_state (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    profile     TEXT NOT NULL,               -- public / intranet / uncertain
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS network_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    old_profile TEXT,
    new_profile TEXT NOT NULL,
    health_ok   INTEGER NOT NULL,
    detail      TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    url         TEXT NOT NULL,
    source      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',   -- queued / running / done / failed / uncertain
    stage       TEXT NOT NULL DEFAULT 'queued',   -- 细分阶段，供页面显示进度
    attempts    INTEGER NOT NULL DEFAULT 0,
    article_id  INTEGER,
    draft_hash  TEXT,
    result_json TEXT,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    updated_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_ingest_jobs_status_id
    ON ingest_jobs (status, id);

CREATE TABLE IF NOT EXISTS agent_knowledge (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    content      TEXT NOT NULL,              -- Agent 查证后保存的简短事实/摘要
    source_name  TEXT,                       -- 来源媒体或网站名
    source_url   TEXT,                       -- 可核验的公开来源链接
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     INTEGER NOT NULL,
    chat_id    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at    TEXT,
    error      TEXT,
    UNIQUE(job_id, chat_id)
);

CREATE INDEX IF NOT EXISTS idx_job_notifications_pending
    ON job_notifications (sent_at, job_id);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # 已有的数据库是第 1 课建的，没有 content 这两列；这里做一次小迁移，不删数据。
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}
    for name, ddl in (("content", "TEXT"), ("content_hash", "TEXT")):
        if name not in columns:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {name} {ddl}")
    conn.commit()


def save_article(conn: sqlite3.Connection, article: dict) -> bool:
    """保存一篇文章。返回 True=新文章，False=已经存在（被去重）。"""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO articles
            (url, title, source, region, summary, published_at, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            article["url"],
            article["title"],
            article.get("source"),
            article.get("region"),
            article.get("summary"),
            article.get("published_at"),
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
        ),
    )
    conn.commit()
    return cur.rowcount == 1


def parse_datetime(value: str | None) -> datetime | None:
    """把 RSS 里的日期字符串转成带时区的 datetime；解析不了就返回 None。"""
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _sort_time(row: dict) -> datetime:
    return (
        parse_datetime(row.get("published_at"))
        or parse_datetime(row.get("fetched_at"))
        or datetime.min.replace(tzinfo=timezone.utc)
    )


def get_article(conn: sqlite3.Connection, article_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    return dict(row) if row is not None else None


def get_article_by_url(conn: sqlite3.Connection, url: str) -> dict | None:
    row = conn.execute("SELECT * FROM articles WHERE url = ?", (url,)).fetchone()
    return dict(row) if row is not None else None


def list_articles(
    conn: sqlite3.Connection,
    limit: int = 10,
    region: str | None = None,
    q: str | None = None,
) -> list[dict]:
    """按发布时间倒序返回文章；region 和 q 是可选的筛选条件。"""
    # 列表不返回正文，避免一次传很多字；需要正文时走详情接口。
    sql = (
        "SELECT id, url, title, source, region, summary, published_at, fetched_at "
        "FROM articles"
    )
    clauses: list[str] = []
    values: list[str] = []
    if region:
        clauses.append("region = ?")
        values.append(region)
    if q:
        like = f"%{q}%"
        clauses.append(
            "(title LIKE ? OR source LIKE ? OR summary LIKE ? "
            "OR COALESCE(content, '') LIKE ?)"
        )
        values.extend([like, like, like, like])
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)

    rows = [dict(row) for row in conn.execute(sql, values).fetchall()]
    rows.sort(key=_sort_time, reverse=True)
    return rows[:limit]


def articles_needing_content(conn: sqlite3.Connection, limit: int = 5) -> list[dict]:
    """找出还没有抽取正文的文章。"""
    rows = conn.execute(
        """
        SELECT id, url, title FROM articles
        WHERE content IS NULL OR TRIM(content) = ''
        ORDER BY id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def update_article_content(conn: sqlite3.Connection, article_id: int, content: str) -> str:
    """保存正文并返回内容哈希。"""
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    conn.execute(
        "UPDATE articles SET content = ?, content_hash = ? WHERE id = ?",
        (content, content_hash, article_id),
    )
    conn.commit()
    return content_hash


def articles_needing_clean(conn: sqlite3.Connection, limit: int = 5) -> list[dict]:
    """找出有正文、但还没有“基于当前正文”的草稿的文章。"""
    rows = conn.execute(
        """
        SELECT a.* FROM articles a
        LEFT JOIN drafts d
          ON d.article_id = a.id AND d.content_hash = a.content_hash
        WHERE a.content IS NOT NULL AND TRIM(a.content) <> '' AND d.id IS NULL
        ORDER BY a.id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def save_draft(
    conn: sqlite3.Connection,
    article_id: int,
    cleaned: dict,
    content_hash: str,
    model_alias: str,
    model_version: str,
) -> dict:
    """保存/更新一篇的清洗草稿，并返回 draft_hash。"""
    payload = {
        "title": cleaned["title"],
        "summary": cleaned["summary"],
        "tags": cleaned["tags"],
        "dimension": cleaned["dimension"],
        "body": cleaned["body"],
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    draft_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO drafts
            (article_id, title, summary, tags_json, dimension, body, draft_hash,
             content_hash, model_alias, model_version, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(article_id) DO UPDATE SET
            title = excluded.title,
            summary = excluded.summary,
            tags_json = excluded.tags_json,
            dimension = excluded.dimension,
            body = excluded.body,
            draft_hash = excluded.draft_hash,
            content_hash = excluded.content_hash,
            model_alias = excluded.model_alias,
            model_version = excluded.model_version,
            updated_at = excluded.updated_at
        """,
        (
            article_id,
            cleaned["title"],
            cleaned["summary"],
            json.dumps(cleaned["tags"], ensure_ascii=False),
            cleaned["dimension"],
            cleaned["body"],
            draft_hash,
            content_hash,
            model_alias,
            model_version,
            now,
            now,
        ),
    )
    conn.commit()
    return {"article_id": article_id, "draft_hash": draft_hash, "updated_at": now}


def get_draft(conn: sqlite3.Connection, article_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM drafts WHERE article_id = ?", (article_id,)).fetchone()
    if row is None:
        return None
    draft = dict(row)
    draft["tags"] = json.loads(draft.pop("tags_json"))
    return draft


def latest_approval(
    conn: sqlite3.Connection, article_id: int, draft_hash: str | None = None
) -> dict | None:
    """取最新一条审核记录；传 draft_hash 时只看针对这一版草稿的记录。"""
    if draft_hash is None:
        row = conn.execute(
            "SELECT * FROM approvals WHERE article_id = ? ORDER BY id DESC LIMIT 1",
            (article_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT * FROM approvals
            WHERE article_id = ? AND draft_hash = ?
            ORDER BY id DESC LIMIT 1
            """,
            (article_id, draft_hash),
        ).fetchone()
    return dict(row) if row is not None else None


def approval_history(conn: sqlite3.Connection, article_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM approvals WHERE article_id = ? ORDER BY id DESC",
        (article_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def save_approval(
    conn: sqlite3.Connection,
    article_id: int,
    draft_hash: str,
    action: str,
    reviewer: str,
    reason: str | None = None,
) -> dict:
    """写一条审核记录。action 只能是 approved / rejected。"""
    if action not in ("approved", "rejected"):
        raise ValueError("action 必须是 approved 或 rejected")
    draft = get_draft(conn, article_id)
    if draft is None:
        raise ValueError("这篇文章还没有草稿")
    if draft["draft_hash"] != draft_hash:
        raise ValueError("草稿已经变化，旧 draft_hash 不能用来确认")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT INTO approvals (article_id, draft_hash, action, reviewer, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (article_id, draft_hash, action, reviewer, reason, now),
    )
    conn.commit()
    return {
        "id": cur.lastrowid,
        "article_id": article_id,
        "draft_hash": draft_hash,
        "action": action,
        "reviewer": reviewer,
        "reason": reason,
        "created_at": now,
    }


def list_drafts(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """列出草稿及它当前这一版的审核状态。"""
    rows = conn.execute(
        """
        SELECT d.*, a.title AS article_title, a.url, a.source
        FROM drafts d
        JOIN articles a ON a.id = d.article_id
        ORDER BY d.article_id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    result: list[dict] = []
    for row in rows:
        draft = dict(row)
        draft["tags"] = json.loads(draft.pop("tags_json"))
        latest = latest_approval(conn, draft["article_id"], draft["draft_hash"])
        draft["review_action"] = latest["action"] if latest else None
        draft["reviewer"] = latest["reviewer"] if latest else None
        draft["reviewed_at"] = latest["created_at"] if latest else None
        draft["review_reason"] = latest["reason"] if latest else None
        commit = latest_commit(conn, draft["article_id"])
        if commit is not None and commit["draft_hash"] == draft["draft_hash"]:
            draft["commit_sha"] = commit["commit_sha"]
            draft["commit_file"] = commit["file_path"]
            draft["committed_at"] = commit["created_at"]
        else:
            draft["commit_sha"] = None
            draft["commit_file"] = None
            draft["committed_at"] = None
        result.append(draft)
    return result


def has_commit(conn: sqlite3.Connection, article_id: int, draft_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM commits WHERE article_id = ? AND draft_hash = ? LIMIT 1",
        (article_id, draft_hash),
    ).fetchone()
    return row is not None


def record_commit(
    conn: sqlite3.Connection,
    article_id: int,
    content_id: str,
    draft_hash: str,
    commit_sha: str,
    file_path: str,
) -> dict:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO commits
            (article_id, content_id, draft_hash, commit_sha, file_path, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (article_id, content_id, draft_hash, commit_sha, file_path, now),
    )
    conn.commit()
    return {
        "article_id": article_id,
        "content_id": content_id,
        "draft_hash": draft_hash,
        "commit_sha": commit_sha,
        "file_path": file_path,
        "created_at": now,
    }


def latest_commit(conn: sqlite3.Connection, article_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM commits WHERE article_id = ? ORDER BY id DESC LIMIT 1",
        (article_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def publishable_drafts(conn: sqlite3.Connection, limit: int = 5) -> list[dict]:
    """找出“当前这一版已确认、且还没有提交过”的草稿。"""
    result: list[dict] = []
    for draft in list_drafts(conn, limit=1000):
        if draft["review_action"] != "approved":
            continue
        if has_commit(conn, draft["article_id"], draft["draft_hash"]):
            continue
        result.append(draft)
        if len(result) >= limit:
            break
    return result


def save_event_once(
    conn: sqlite3.Connection,
    event_id: str,
    source: str,
    action: str,
    chat_id: str | None = None,
    user_id: str | None = None,
    message_id: str | None = None,
    text: str | None = None,
) -> bool:
    """先落盘事件，再处理；同一个 event_id 只接受一次。"""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO events
            (event_id, source, action, chat_id, user_id, message_id, text, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (event_id, source, action, chat_id, user_id, message_id, text, now),
    )
    conn.commit()
    return cur.rowcount == 1


def update_event(
    conn: sqlite3.Connection, event_id: str, status: str, error: str | None = None
) -> None:
    conn.execute(
        "UPDATE events SET status = ?, error = ? WHERE event_id = ?",
        (status, error, event_id),
    )
    conn.commit()


def get_network_state(
    conn: sqlite3.Connection, default_profile: str = "intranet"
) -> dict:
    """取当前网络 profile；没有记录时写入默认值。"""
    row = conn.execute(
        "SELECT profile, updated_at FROM network_state WHERE id = 1"
    ).fetchone()
    if row is not None:
        return {"profile": row["profile"], "updated_at": row["updated_at"]}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO network_state (id, profile, updated_at) VALUES (1, ?, ?)",
        (default_profile, now),
    )
    conn.commit()
    return {"profile": default_profile, "updated_at": now}


def set_network_state(conn: sqlite3.Connection, profile: str) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO network_state (id, profile, updated_at)
        VALUES (1, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            profile = excluded.profile,
            updated_at = excluded.updated_at
        """,
        (profile, now),
    )
    conn.commit()


def record_network_event(
    conn: sqlite3.Connection,
    old_profile: str,
    new_profile: str,
    health_ok: bool,
    detail: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO network_events
            (old_profile, new_profile, health_ok, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (old_profile, new_profile, 1 if health_ok else 0, detail, now),
    )
    conn.commit()


def digest_articles(
    conn: sqlite3.Connection,
    hours: int = 24,
    limit: int = 20,
    region: str | None = None,
    q: str | None = None,
) -> list[dict]:
    """返回最近 hours 小时内的候选文章，供模型生成日报。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    result: list[dict] = []
    for row in list_articles(conn, limit=100000, region=region, q=q):
        if _sort_time(row) < cutoff:
            continue
        row["excerpt"] = (row.get("summary") or "")[:300]
        result.append(row)
        if len(result) >= limit:
            break
    return result
