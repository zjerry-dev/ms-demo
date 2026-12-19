"""第 10 课：模拟 xGate 网络切换与 profile 闸门。

给本地演示用的确定性版本：
    public    ：可以抓公网来源
    intranet  ：可以本地审核后提交到知识库仓库
    uncertain ：健康检查失败后的状态，所有需要网络的逻辑都停

真实环境里，切换动作会调用公司的 xGate；这里用本机网络请求和本地
knowledge-base git 仓库模拟健康检查。

运行示例（在 hotspot-demo 目录下）：
    .venv\\Scripts\\python.exe -m app.network status
    .venv\\Scripts\\python.exe -m app.network switch public
    .venv\\Scripts\\python.exe -m app.network switch intranet
"""

from __future__ import annotations

import argparse
import os
import sys
from urllib.request import Request, urlopen

from app import codehub, db, settings

DEFAULT_PROFILE = "intranet"
USER_AGENT = "HotspotDemo/0.1 (network health check)"
DEFAULT_PUBLIC_HEALTH_URL = "https://www.qbitai.com/feed"


class NetworkBlockedError(ValueError):
    """当前 profile 不允许执行这个网络操作。"""


def current_profile(conn) -> str:
    return db.get_network_state(conn, DEFAULT_PROFILE)["profile"]


def require_profile(conn, required: str) -> None:
    profile = current_profile(conn)
    if profile == "uncertain":
        raise NetworkBlockedError(
            "网络状态不确定（uncertain），已暂停所有网络操作；"
            "请先运行 python -m app.network switch public|intranet 重新检查"
        )
    if profile != required:
        raise NetworkBlockedError(
            f"当前网络 profile 是 {profile}，这个操作需要 {required}；"
            f"先运行 python -m app.network switch {required}"
        )


def check_public_health(timeout: int = 5) -> tuple[bool, str]:
    settings.load_dotenv()
    url = (
        os.environ.get("HOTSPOT_PUBLIC_HEALTH_URL", "").strip()
        or DEFAULT_PUBLIC_HEALTH_URL
    )
    try:
        request = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(request, timeout=timeout) as response:
            response.read(1024)
        return True, f"公网来源可达（{url}）"
    except Exception as exc:
        return False, f"公网来源不可达：{type(exc).__name__}: {exc}"


def check_intranet_health() -> tuple[bool, str]:
    repo = settings.ROOT / "knowledge-base" / ".git"
    if not repo.exists():
        return False, "本地知识库仓库还没初始化（模拟 CodeHub 不可达）"
    if codehub.configured():
        try:
            ok, detail = codehub.health_check()
        except Exception as exc:
            return False, f"检查 CodeHub 远端失败：{type(exc).__name__}: {exc}"
        if ok:
            return True, f"本地知识库 git 仓库存在，{detail}"
        return False, f"本地知识库存在，但 {detail}"
    return True, "本地知识库 git 仓库存在（模拟 CodeHub 可达）"


def check_health(profile: str) -> tuple[bool, str]:
    if profile == "public":
        return check_public_health()
    if profile == "intranet":
        return check_intranet_health()
    raise ValueError("profile 只能是 public 或 intranet")


def switch_profile(conn, target: str, simulate_failure: bool = False) -> dict:
    """模拟切网：执行健康检查，失败就落到 uncertain，并写审计记录。"""
    if target not in ("public", "intranet"):
        raise ValueError("profile 只能是 public 或 intranet")
    old_profile = current_profile(conn)
    if simulate_failure:
        health_ok, detail = False, "手动模拟：健康检查失败"
    else:
        health_ok, detail = check_health(target)
    new_profile = target if health_ok else "uncertain"
    db.set_network_state(conn, new_profile)
    db.record_network_event(conn, old_profile, new_profile, health_ok, detail)
    return {
        "old_profile": old_profile,
        "new_profile": new_profile,
        "health_ok": health_ok,
        "detail": detail,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="第 10 课：模拟网络 profile 切换")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="查看当前网络 profile 和最近的切换记录")
    switch = sub.add_parser("switch", help="模拟切到 public 或 intranet")
    switch.add_argument("target", choices=["public", "intranet"])
    switch.add_argument(
        "--fail-health", action="store_true", help="模拟健康检查失败，验证 uncertain 状态"
    )
    args = parser.parse_args()

    conn = db.connect()
    db.init_db(conn)
    try:
        if args.command == "status":
            state = db.get_network_state(conn, DEFAULT_PROFILE)
            print(f"当前网络 profile：{state['profile']}（更新于 {state['updated_at']}）")
            rows = conn.execute(
                """
                SELECT old_profile, new_profile, health_ok, detail, created_at
                FROM network_events ORDER BY id DESC LIMIT 5
                """
            ).fetchall()
            if rows:
                print("最近的切换记录（新→旧）：")
                for row in rows:
                    ok = "成功" if row["health_ok"] else "失败"
                    print(
                        f"  - {row['created_at']} {row['old_profile']} → "
                        f"{row['new_profile']}（健康检查{ok}：{row['detail']}）"
                    )
            else:
                print("还没有切换记录。")
            return 0

        result = switch_profile(conn, args.target, simulate_failure=args.fail_health)
        if result["health_ok"]:
            print(
                f"切换成功：{result['old_profile']} → {result['new_profile']}；"
                f"{result['detail']}"
            )
            return 0
        print(
            f"切换失败：{result['old_profile']} → {result['new_profile']}；"
            f"{result['detail']}。现在所有网络操作会被暂停，直到重新切换成功。"
        )
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
