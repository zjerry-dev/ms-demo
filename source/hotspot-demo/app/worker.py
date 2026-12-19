"""方案 B：独立的后台 worker。

启动后不断从 ingest_jobs 队列领取任务，按阶段自动切网、抓取、切回内网、
调用内网模型清洗。agent/页面只负责入队和查看状态，不等待这个进程。

运行示例（项目目录下）：
    .venv\\Scripts\\python.exe -m app.worker

只运行一个 worker 进程；它按顺序一次处理一个任务，避免多个任务同时切网。

本地故障演练（正常演示不要带）：
    python -m app.worker --sim-delay-ms 2000
    python -m app.worker --sim-fail-stage fetch
也可用 HOTSPOT_SIM_STAGE_DELAY_MS / HOTSPOT_SIM_FAIL_STAGE 环境变量。
"""

from __future__ import annotations

import argparse
import os
import time
import traceback

from app import automation, db, job_queue, network

SIM_FAIL_STAGES = ("switch_public", "fetch", "switch_intranet", "clean")


def _acquire_worker_lock():
    """用 Windows 文件锁保证同一时间只有一个 worker 在切换网络。"""
    import msvcrt

    lock_path = db.ROOT / "data" / "worker.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    if lock_path.stat().st_size == 0:
        handle.write(b"worker")
        handle.flush()
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def _release_worker_lock(handle) -> None:
    if handle is None:
        return
    try:
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        handle.close()


def process_job(
    conn,
    job: dict,
    *,
    sim_fail_stage: str | None = None,
    stage_delay_ms: int = 0,
) -> str:
    """处理一个已经领取的任务，返回最终状态。

    sim_fail_stage / stage_delay_ms 只用于本地故障演练。
    """
    job_id = job["id"]

    def on_stage(stage: str) -> None:
        job_queue.update_job_stage(conn, job_id, stage)
        print(f"[worker] #{job_id} stage={stage}", flush=True)
        if stage_delay_ms > 0:
            time.sleep(stage_delay_ms / 1000)

    try:
        result = automation.submit_url_with_network(
            conn,
            job["url"],
            source=job["source"],
            on_stage=on_stage,
            sim_fail_stage=sim_fail_stage,
        )
    except network.NetworkBlockedError as exc:
        job_queue.fail_job(conn, job_id, "uncertain", str(exc))
        print(f"[worker] #{job_id} uncertain: {exc}", flush=True)
        return "uncertain"
    except Exception as exc:
        status = "uncertain" if network.current_profile(conn) == "uncertain" else "failed"
        message = f"{type(exc).__name__}: {exc}"
        job_queue.fail_job(conn, job_id, status, message)
        print(f"[worker] #{job_id} {status}: {message}", flush=True)
        return status
    else:
        job_queue.complete_job(conn, job_id, result)
        if result.get("existing"):
            print(f"[worker] #{job_id} done (已有草稿 article_id={result.get('article_id')})", flush=True)
        else:
            print(f"[worker] #{job_id} done (article_id={result.get('article_id')})", flush=True)
        return "done"


def run_once(
    conn,
    *,
    sim_fail_stage: str | None = None,
    stage_delay_ms: int = 0,
) -> dict | None:
    """领取并处理一个任务；没有 queued 任务时返回 None。"""
    job = job_queue.claim_next_job(conn)
    if job is None:
        return None
    print(f"[worker] 领取任务 #{job['id']}，attempts={job['attempts']}，{job['url']}", flush=True)
    status = process_job(
        conn,
        job,
        sim_fail_stage=sim_fail_stage,
        stage_delay_ms=stage_delay_ms,
    )
    return {"id": job["id"], "status": status}


def main() -> int:
    parser = argparse.ArgumentParser(description="行业热点采集后台 worker（方案 B 模拟）")
    parser.add_argument("--poll", type=float, default=0.5, help="队列为空时的轮询间隔秒数，默认 0.5")
    parser.add_argument("--once", action="store_true", help="只处理当前队列里的任务后退出")
    parser.add_argument(
        "--sim-delay-ms",
        type=int,
        default=int(os.environ.get("HOTSPOT_SIM_STAGE_DELAY_MS", "0") or 0),
        help="本地故障演练：每个阶段后暂停多少毫秒（也可用环境变量 HOTSPOT_SIM_STAGE_DELAY_MS）",
    )
    parser.add_argument(
        "--sim-fail-stage",
        choices=SIM_FAIL_STAGES,
        default=os.environ.get("HOTSPOT_SIM_FAIL_STAGE") or None,
        help="本地故障演练：在哪个阶段注入失败（也可用环境变量 HOTSPOT_SIM_FAIL_STAGE）",
    )
    args = parser.parse_args()
    if args.sim_delay_ms < 0:
        parser.error("--sim-delay-ms 不能为负数")
    if args.sim_fail_stage and args.sim_fail_stage not in SIM_FAIL_STAGES:
        parser.error("HOTSPOT_SIM_FAIL_STAGE 只能是 " + " / ".join(SIM_FAIL_STAGES))

    lock = _acquire_worker_lock()
    if lock is None:
        print("[worker] 已有另一个 worker 正在运行，本次退出", flush=True)
        return 2
    conn = db.connect()
    db.init_db(conn)
    try:
        recovered = job_queue.requeue_interrupted_jobs(conn)
        if recovered:
            print(f"[worker] 上次中断：{recovered} 个 running 任务已重新排队", flush=True)
        if args.sim_delay_ms or args.sim_fail_stage:
            print(
                f"[worker] 本地故障注入已开启：delay_ms={args.sim_delay_ms}, fail_stage={args.sim_fail_stage or '无'}",
                flush=True,
            )
        print("[worker] 已启动，等待 ingest_jobs 任务…", flush=True)
        if args.once:
            while run_once(
                conn,
                sim_fail_stage=args.sim_fail_stage,
                stage_delay_ms=args.sim_delay_ms,
            ) is not None:
                pass
            return 0
        try:
            while True:
                finished = run_once(
                    conn,
                    sim_fail_stage=args.sim_fail_stage,
                    stage_delay_ms=args.sim_delay_ms,
                )
                if finished is None:
                    time.sleep(max(0.05, args.poll))
        except KeyboardInterrupt:
            print("[worker] 收到中断，退出", flush=True)
            return 0
    finally:
        conn.close()
        _release_worker_lock(lock)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
