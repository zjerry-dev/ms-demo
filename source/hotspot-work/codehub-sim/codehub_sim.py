"""本地 CodeHub 模拟服务（最小 HTTP Git 远端）。

只用于本地测试：把 git-http-backend 包成一个 HTTP 服务，让 git 客户端可以
通过 http://127.0.0.1:3001/... 进行 clone / fetch / push。

这不是 CodeHub 的完整实现；它模拟的是远端 Git 仓库的核心行为：
- HTTP 远端 URL；
- 裸仓库、默认分支、提交历史；
- 接收正常 push；
- bare 仓库配置阻止主分支强推/删除。
"""

from __future__ import annotations

import argparse
import html
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


def git_executable() -> str:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("找不到 git 可执行文件")
    return git


def _git_output(git: str, repo: Path, args: list[str]) -> str:
    result = subprocess.run(
        [git, "--git-dir", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _markdown_title(text: str) -> str | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("title:"):
            value = line.split(":", 1)[1].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            return value or None
    return None


def _commit_article_titles(git: str, repo: Path, commit: str) -> list[str]:
    names = _git_output(
        git, repo, ["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit]
    ).splitlines()
    titles: list[str] = []
    for name in names:
        if not name.endswith(".md"):
            continue
        text = _git_output(git, repo, ["show", f"{commit}:{name}"])
        title = _markdown_title(text)
        titles.append(title or Path(name).stem)
    return titles


def render_dashboard(root: Path) -> bytes:
    git = git_executable()
    rows = []
    for repo in sorted(root.iterdir()):
        if not repo.is_dir() or not (repo / "HEAD").exists():
            continue
        name = html.escape(repo.name)
        branch = html.escape(_git_output(git, repo, ["symbolic-ref", "--short", "HEAD"]) or "未知")
        protected = _git_output(git, repo, ["config", "--get", "receive.denyNonFastForwards"]).lower() == "true"
        branches = [
            line.strip()
            for line in _git_output(git, repo, ["for-each-ref", "--format=%(refname:short)", "refs/heads"]).splitlines()
            if line.strip()
        ]
        log = _git_output(
            git,
            repo,
            ["log", "-5", "--date=short", "--format=%H%x09%h%x09%ad%x09%s"],
        )
        commits_html = []
        for line in log.splitlines():
            parts = line.split("\t", 3)
            if len(parts) != 4:
                continue
            full_sha, short_sha, date, subject = parts
            titles_html = "".join(
                f'<div class="commit-title">文章：{html.escape(title)}</div>'
                for title in _commit_article_titles(git, repo, full_sha)
            )
            commits_html.append(
                f'<div class="commit"><span class="hash">{html.escape(short_sha)}</span>'
                f' <span class="date">{html.escape(date)}</span>'
                f' <span class="subject">{html.escape(subject)}</span>'
                f"{titles_html}</div>"
            )
        log_html = "".join(commits_html) or "（还没有提交）"
        branches_html = "、".join(html.escape(item) for item in branches) or "（无）"
        rows.append(
            f"""
            <section class="repo">
              <h2>{name}</h2>
              <div class="meta">默认分支：<b>{branch}</b>　分支：{branches_html}</div>
              <div class="meta">主分支保护：{'已开启（拒绝强推/删除）' if protected else '未开启'}</div>
              <div class="commits-label">最近提交（最新在上）</div>
              <div class="commits">{log_html}</div>
            </section>
            """
        )
    body = "".join(rows) or "<p>还没有仓库。</p>"
    page = f"""
    <!doctype html>
    <html lang="zh-CN">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>CodeHub 模拟远端</title>
      <style>
        body {{ margin: 0; background: #f5f7fb; color: #172033; font-family: "Segoe UI", "Microsoft YaHei", sans-serif; }}
        main {{ max-width: 980px; margin: 40px auto; padding: 0 24px; }}
        .banner {{ background: #172033; color: #fff; padding: 20px 24px; border-radius: 14px; margin-bottom: 22px; }}
        .banner h1 {{ margin: 0 0 8px; font-size: 22px; }}
        .banner p {{ margin: 0; color: #c9d4e6; line-height: 1.7; }}
        .repo {{ background: #fff; border: 1px solid #e3e9f2; border-radius: 14px; padding: 20px 24px; margin: 16px 0; }}
        .repo h2 {{ margin: 0 0 10px; font-size: 20px; }}
        .meta {{ color: #59657a; font-size: 14px; margin: 4px 0; }}
        .commits-label {{ color: #59657a; font-size: 13px; margin: 14px 0 6px; }}
        .commits {{ background: #f7f9fc; padding: 4px 14px; border-radius: 10px; }}
        .commit {{ padding: 10px 0; border-bottom: 1px solid #e3e9f2; font-size: 13px; line-height: 1.6; }}
        .commit:last-child {{ border-bottom: none; }}
        .hash {{ font-family: ui-monospace, "Consolas", monospace; color: #59657a; }}
        .date {{ color: #59657a; }}
        .subject {{ color: #59657a; }}
        .commit-title {{ color: #172033; font-size: 15px; font-weight: 600; margin-top: 2px; }}
        a {{ color: #2563eb; text-decoration: none; }}
      </style>
    </head>
    <body>
      <main>
        <div class="banner">
          <h1>CodeHub 模拟远端</h1>
          <p>这是本地测试服务，不是公司的 CodeHub。它提供 HTTP Git 远端（clone/fetch/push）、默认分支、提交历史和主分支保护；不包含 CodeHub 的账号、SSO、MR 和审批界面。</p>
        </div>
        {body}
      </main>
    </body>
    </html>
    """
    return page.encode("utf-8")


class GitHttpHandler(BaseHTTPRequestHandler):
    server_version = "CodeHubSim/0.1"
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _read_chunked(self) -> bytes:
        chunks = []
        while True:
            line = self.rfile.readline().strip()
            if not line:
                continue
            size = int(line.split(b";", 1)[0], 16)
            if size == 0:
                self.rfile.readline()
                break
            chunks.append(self.rfile.read(size))
            self.rfile.read(2)
        return b"".join(chunks)

    def _read_request_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            return self._read_chunked()
        length = int(self.headers.get("Content-Length") or "0")
        return self.rfile.read(length) if length else b""

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_request_body() if method == "POST" else b""
        env = os.environ.copy()
        env.update(
            {
                "GIT_PROJECT_ROOT": str(self.server.repo_root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "GIT_HTTP_MAX_REQUEST_BUFFER": "100M",
                "PATH_INFO": path,
                "REQUEST_METHOD": method,
                "QUERY_STRING": parsed.query,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
                "SERVER_NAME": self.server.server_address[0],
                "SERVER_PORT": str(self.server.server_address[1]),
                "SERVER_PROTOCOL": self.request_version,
                "REMOTE_ADDR": self.client_address[0],
                "REMOTE_USER": "local-agent",
                "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            }
        )
        try:
            result = subprocess.run(
                [git_executable(), "http-backend"],
                cwd=str(self.server.repo_root),
                env=env,
                input=body,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                check=False,
            )
        except Exception as exc:
            self._send(500, [("Content-Type", "text/plain; charset=utf-8")], f"git backend error: {exc}".encode())
            return

        raw = result.stdout
        if b"\r\n\r\n" in raw:
            head, payload = raw.split(b"\r\n\r\n", 1)
            crlf = True
        elif b"\n\n" in raw:
            head, payload = raw.split(b"\n\n", 1)
            crlf = False
        else:
            self._send(
                502,
                [("Content-Type", "text/plain; charset=utf-8")],
                (result.stderr or raw or b"empty http-backend response")[:1000],
            )
            return

        status = 200
        headers: list[tuple[str, str]] = []
        for line in head.replace(b"\r\n", b"\n").split(b"\n"):
            if not line:
                continue
            name, _, value = line.partition(b":")
            name_text = name.decode("latin-1").strip()
            value_text = value.decode("latin-1").strip()
            if name_text.lower() == "status":
                try:
                    status = int(value_text.split(" ", 1)[0])
                except ValueError:
                    status = 200
            elif name_text.lower() not in ("content-length", "transfer-encoding", "connection"):
                headers.append((name_text, value_text))
        self._send(status, headers, payload)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html", "/dashboard"):
            try:
                self._send(200, [("Content-Type", "text/html; charset=utf-8")], render_dashboard(self.server.repo_root))
            except Exception as exc:
                self._send(500, [("Content-Type", "text/plain; charset=utf-8")], f"dashboard error: {exc}".encode())
            return
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")


class GitHttpServer(ThreadingHTTPServer):
    def __init__(self, address, handler, repo_root: Path):
        super().__init__(address, handler)
        self.repo_root = repo_root


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 CodeHub 模拟服务")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent / "repos"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3001)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"仓库根目录不存在：{root}")
        return 1
    server = GitHttpServer((args.host, args.port), GitHttpHandler, root)
    print(f"CodeHub Sim listening on http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
