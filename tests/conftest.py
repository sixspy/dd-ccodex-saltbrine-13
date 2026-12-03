"""pytest 夹具。"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.humidity_stub import get_humidity_stub
from backend.identity import IdentityService
from backend.refract_stub import get_refract_stub
from backend.store import SaltbrineStore, set_store
import app as app_module

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "fixtures" / "seed.json"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("SALTBRINE_DB", str(db_file))
    store = SaltbrineStore(str(db_file))
    store.load_seed_file(SEED)
    set_store(store)
    get_refract_stub().reset_for_tests()
    get_humidity_stub().reset_for_tests()
    IdentityService(store).clear_sessions_for_tests()
    with TestClient(app_module.app) as c:
        yield c, store


def login_writer(client: TestClient) -> str:
    r = client.post("/api/auth/login", json={"username": "salter", "password": "brine-demo"})
    assert r.status_code == 200
    token = r.json()["token"]
    client.headers.update({"X-Saltbrine-Token": token})
    return token


# ---------------------------------------------------------------------------
# saltbrine-13 · 封存令牌双抢（双裂封条）共用探针
# ---------------------------------------------------------------------------

#: 令牌柜卡位命名口径：每条蒸发采集对应一枚封存令牌。
SEAL_TOKEN_KEY = "seal_token:evap:{evap_id}"


def fresh_evap_reading(store, tag: str, brix: float = 21.5) -> int:
    """直插一条达封存门槛的蒸发采集，避开 API 噪音。"""
    return store.execute(
        """
        INSERT INTO sb_evap_reading(pool_code, sampled_at, brix_value, surface_temp_c,
            refract_source, operator_name, humidity_source)
        VALUES (?,?,?,30.0,'manual','竞态','manual')
        """,
        (f"ZF-F13-{tag}", "2025-12-03T00:00:00Z", brix),
    )


def align_seal_check_spy(store, monkeypatch) -> None:
    """把双路请求对齐到「查重」卡点前，稳定撑开双抢窗口。

    仅拦截 store.fetch_one 中针对 sb_brine_seal 的查重读；
    修复后查重随事务内联（conn.execute），探针自然失效，不影响断言。
    """
    barrier = threading.Barrier(2, timeout=10)
    orig = store.fetch_one

    def spy(sql, params=()):
        if "FROM sb_brine_seal" in sql and "evap_reading_id=?" in sql and "status='sealed'" in sql:
            try:
                barrier.wait(timeout=10)
            except threading.BrokenBarrierError:
                pass
        return orig(sql, params)

    monkeypatch.setattr(store, "fetch_one", spy)


def fire_seal_pair(token: str, evap_id: int) -> dict:
    """铜铃双响：两路 /api/seal/create 在同一栅栏后同时放出。"""
    import app as app_module

    barrier = threading.Barrier(2)
    results: dict = {}

    def worker(tag: str) -> None:
        c = TestClient(app_module.app)
        c.headers.update({"X-Saltbrine-Token": token})
        barrier.wait(timeout=15)
        r = c.post(
            "/api/seal/create",
            json={"evap_reading_id": evap_id, "witness": f"竞态{tag}"},
        )
        results[tag] = r

    threads = [threading.Thread(target=worker, args=(tag,)) for tag in ("甲", "乙")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(results) == 2, "双路请求未全部返回"
    return results