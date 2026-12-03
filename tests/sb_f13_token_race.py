"""saltbrine-13 · 争用失败测：并发双请求抢同一封存令牌卡位。

口径（甲写法）：同一蒸发采集的封存令牌仅唯一持有者。
双抢必须一路 200 一路 409（铜铃次响被拒），正式册仅一册、令牌柜仅一牌。
缺陷期：两路皆 200 双裂并入册 —— 本测须见红。
"""
from __future__ import annotations

from conftest import (
    SEAL_TOKEN_KEY,
    align_seal_check_spy,
    fire_seal_pair,
    fresh_evap_reading,
    login_writer,
)

ROUNDS = 3


def test_seal_token_slot_single_holder_under_race(client, monkeypatch):
    c, store = client
    token = login_writer(c)
    align_seal_check_spy(store, monkeypatch)
    for round_no in range(ROUNDS):
        evap_id = fresh_evap_reading(store, f"RACE-{round_no}")
        results = fire_seal_pair(token, evap_id)
        statuses = sorted(r.status_code for r in results.values())
        assert statuses == [200, 409], (
            f"第{round_no}轮双抢皆响应成功：{statuses}，次响未被拒"
        )
        loser = next(r for r in results.values() if r.status_code == 409)
        assert loser.json()["detail"]["code"] == "SEAL_TOKEN_HELD"
        rows = store.fetch_all(
            "SELECT * FROM sb_brine_seal WHERE evap_reading_id=? AND status='sealed'",
            (evap_id,),
        )
        assert len(rows) == 1, f"第{round_no}轮正式册出现 {len(rows)} 名持有者"
        locks = store.fetch_all(
            "SELECT * FROM sb_resource_lock WHERE resource_key=?",
            (SEAL_TOKEN_KEY.format(evap_id=evap_id),),
        )
        assert len(locks) == 1, "令牌柜卡位应仅首响者一牌"
        assert rows[0]["seal_code"] in locks[0]["holder"]
