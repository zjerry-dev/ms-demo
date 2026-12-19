"""CodeHub / 远端 Git 适配层。

当前默认可以接到本地“CodeHub 模拟远端”，以后只需在 .env 里把
HOTSPOT_CODEHUB_REMOTE 换成真实 CodeHub 仓库地址即可复用同一套逻辑。

配置项：
    HOTSPOT_CODEHUB_REMOTE   远端仓库 URL；为空时不推远端、只做本地提交
    HOTSPOT_CODEHUB_BRANCH   目标分支，默认 main
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from app import settings

REMOTE_ENV = "HOTSPOT_CODEHUB_REMOTE"
BRANCH_ENV = "HOTSPOT_CODEHUB_BRANCH"
DEFAULT_BRANCH = "main"
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]+$")


def remote_url() -> str:
    settings.load_dotenv()
    return os.environ.get(REMOTE_ENV, "").strip()


def branch_name() -> str:
    settings.load_dotenv()
    branch = os.environ.get(BRANCH_ENV, DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
    if (
        not BRANCH_PATTERN.fullmatch(branch)
        or branch.startswith(("-", "/"))
        or branch.endswith("/")
        or ".." in branch
    ):
        raise ValueError(f"{BRANCH_ENV} 不是合法的分支名：{branch!r}")
    return branch


def configured() -> bool:
    return bool(remote_url())


def _safe_detail(text: str, url: str) -> str:
    detail = (text or "").strip()
    if url:
        detail = detail.replace(url, "<CodeHub remote>")
    return detail[:500]


def _run_git(repo: Path | None, args: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    command = ["git"]
    if repo is not None:
        command.extend(["-C", str(repo)])
    command.extend(args)
    return subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def health_check(timeout: int = 20) -> tuple[bool, str]:
    """检查远端仓库是否可达；不要求目标分支已经存在。"""
    url = remote_url()
    if not url:
        return True, "未配置 CodeHub 远端"
    try:
        result = _run_git(None, ["ls-remote", "--heads", url], timeout=timeout)
    except Exception as exc:
        return False, f"CodeHub 远端连接失败：{type(exc).__name__}: {exc}"
    if result.returncode == 0:
        return True, "CodeHub 远端可达"
    detail = _safe_detail(result.stderr or result.stdout, url)
    return False, f"CodeHub 远端不可达：{detail}"


def sync_before_commit(repo: Path) -> dict:
    """推送前确保远端没有本地缺少的提交；有分叉时停止，绝不覆盖远端。"""
    url = remote_url()
    if not url:
        return {"configured": False}
    branch = branch_name()
    ref = f"refs/heads/{branch}"
    try:
        listed = _run_git(repo, ["ls-remote", "--heads", url, ref], timeout=30)
    except Exception as exc:
        raise RuntimeError(f"检查 CodeHub 远端失败：{type(exc).__name__}: {exc}") from exc
    if listed.returncode != 0:
        detail = _safe_detail(listed.stderr or listed.stdout, url)
        raise RuntimeError(f"检查 CodeHub 远端失败：{detail}")
    if not listed.stdout.strip():
        return {"configured": True, "branch": branch, "remote_branch_exists": False}

    try:
        fetched = _run_git(repo, ["fetch", "--quiet", url, ref], timeout=60)
    except Exception as exc:
        raise RuntimeError(f"拉取 CodeHub 远端失败：{type(exc).__name__}: {exc}") from exc
    if fetched.returncode != 0:
        detail = _safe_detail(fetched.stderr or fetched.stdout, url)
        raise RuntimeError(f"拉取 CodeHub 远端失败：{detail}")

    try:
        ancestor = _run_git(repo, ["merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD"], timeout=30)
    except Exception as exc:
        raise RuntimeError(f"检查远端与本地历史失败：{type(exc).__name__}: {exc}") from exc
    if ancestor.returncode == 1:
        raise RuntimeError(
            "远端分支包含本地没有的提交，不能直接覆盖；请先同步/处理冲突后再提交"
        )
    if ancestor.returncode != 0:
        detail = _safe_detail(ancestor.stderr or ancestor.stdout, url)
        raise RuntimeError(f"检查远端与本地历史失败：{detail}")
    return {"configured": True, "branch": branch, "remote_branch_exists": True}


def push(repo: Path, *, timeout: int = 90) -> dict | None:
    """把当前 HEAD 推到目标分支；失败抛错，不执行 force push。"""
    url = remote_url()
    if not url:
        return None
    branch = branch_name()
    try:
        result = _run_git(
            repo,
            ["push", "--porcelain", url, f"HEAD:refs/heads/{branch}"],
            timeout=timeout,
        )
    except Exception as exc:
        raise RuntimeError(f"推送 CodeHub 失败：{type(exc).__name__}: {exc}") from exc
    if result.returncode != 0:
        detail = _safe_detail(result.stderr or result.stdout, url)
        raise RuntimeError(f"推送 CodeHub 失败：{detail}")
    return {"branch": branch, "pushed": True}
