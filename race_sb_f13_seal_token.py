"""saltbrine-13 · 并发双请求抢卤度封存令牌 — 复现脚本。

双裂封条：对同一条蒸发采集记录，并发发起两路 POST /api/seal/create。
若两路皆 200 且正式封存册（sb_brine_seal）出现同一采集的双持有者，
即复现「双抢封存令牌皆成」。

用法：
    python race_sb_f13_seal_token.py [--rounds 25] [--port 13199]

退出码：
    0 — 复现成功：至少一轮双抢皆成（缺陷存在）
    1 — 未复现：每轮仅唯一持有者（缺陷已修复）
    2 — 脚本自身错误
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

# 必须在 import app 之前钉死独立临时库，避免污染开发库。
_TMP_DIR = Path(tempfile.mkdtemp(prefix="sb_f13_race_"))
os.environ["SALTBRINE_DB"] = str(_TMP_DIR / "race.db")

import httpx  # noqa: E402
import uvicorn  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="saltbrine-13 封存令牌双抢复现")
    parser.add_argument("--rounds", type=int, default=25, help="双抢轮次（默认 25）")
    parser.add_argument("--port", type=int, default=13199, help="本地监听端口（默认 13199）")
    return parser.parse_args()


def start_server(port: int) -> uvicorn.Server:
    import app as app_module  # noqa: PLC0415

    config = uvicorn.Config(
        app_module.app,
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server


def wait_health(client: httpx.Client, port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = client.get(f"http://127.0.0.1:{port}/api/health", timeout=1.0)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("服务未在限定时间内就绪")


def login(client: httpx.Client, base: str) -> str:
    r = client.post(
        f"{base}/api/auth/login",
        json={"username": "salter", "password": "brine-demo"},
        timeout=5.0,
    )
    r.raise_for_status()
    return r.json()["token"]


def fire_pair(base: str, token: str, evap_id: int) -> dict:
    """铜铃双响：两路请求在同一栅栏后同时放出。"""
    barrier = threading.Barrier(2)
    results: dict = {}

    def worker(tag: str) -> None:
        with httpx.Client() as c:
            c.headers.update({"X-Saltbrine-Token": token})
            barrier.wait(timeout=15)
            r = c.post(
                f"{base}/api/seal/create",
                json={"evap_reading_id": evap_id, "witness": f"竞态{tag}"},
                timeout=15.0,
            )
            results[tag] = {"status": r.status_code, "body": r.json()}

    t1 = threading.Thread(target=worker, args=("甲",))
    t2 = threading.Thread(target=worker, args=("乙",))
    t1.start()
    t2.start()
    t1.join(20)
    t2.join(20)
    return results


def main() -> int:
    args = parse_args()
    base = f"http://127.0.0.1:{args.port}"
    server = start_server(args.port)
    try:
        with httpx.Client() as client:
            wait_health(client, args.port)
            token = login(client, base)
            headers = {"X-Saltbrine-Token": token}
            double_rounds = []
            for round_no in range(args.rounds):
                evap = client.post(
                    f"{base}/api/evap/readings/manual",
                    json={"pool_code": f"ZF-RACE-{round_no:02d}", "brix_value": 21.5},
                    headers=headers,
                    timeout=5.0,
                )
                evap.raise_for_status()
                evap_id = evap.json()["item"]["id"]
                results = fire_pair(base, token, evap_id)
                statuses = sorted(v["status"] for v in results.values())
                seals = client.get(f"{base}/api/seal/list", headers=headers, timeout=5.0).json()
                holders = [
                    i for i in seals["items"]
                    if i["evap_reading_id"] == evap_id and i["status"] == "sealed"
                ]
                both_ok = statuses == [200, 200] and len(holders) == 2
                mark = "双抢皆成✗" if both_ok else "唯一持有者✓"
                print(
                    f"第{round_no + 1:02d}轮 采集#{evap_id} 响应={statuses} "
                    f"正式册持有者={len(holders)} → {mark}"
                )
                if both_ok:
                    double_rounds.append(round_no + 1)
            print("-" * 60)
            if double_rounds:
                print(
                    f"复现成功：第 {double_rounds} 轮双抢封存令牌皆成，"
                    f"正式册出现双持有者（双裂封条并入册）。"
                )
                return 0
            print(f"未复现：{args.rounds} 轮均为唯一持有者，次响被拒入册。")
            return 1
    except Exception as exc:  # noqa: BLE001
        print(f"脚本错误：{exc}", file=sys.stderr)
        return 2
    finally:
        server.should_exit = True


if __name__ == "__main__":
    sys.exit(main())
