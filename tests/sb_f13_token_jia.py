"""saltbrine-13 · 失败测甲：盯双路封存皆落正式册。

甲写法口径：封存令牌单持有者占锁捆进同一数据库事务；
第二路失败回滚且封存正式册零增。编年只录铜铃首响，
次响以 seal_token_rejected 分别编号归档但不得并列入册。
缺陷期：双路皆落正式册、编年双录 —— 本测须见红。
"""
from __future__ import annotations

import json

from conftest import (
    SEAL_TOKEN_KEY,
    align_seal_check_spy,
    fire_seal_pair,
    fresh_evap_reading,
    login_writer,
)


def test_jia_loser_rollback_and_formal_registry_zero_growth(client, monkeypatch):
    c, store = client
    token = login_writer(c)
    align_seal_check_spy(store, monkeypatch)
    evap_id = fresh_evap_reading(store, "JIA")

    before = store.fetch_one("SELECT COUNT(*) AS c FROM sb_brine_seal")["c"]
    results = fire_seal_pair(token, evap_id)
    statuses = sorted(r.status_code for r in results.values())
    assert statuses == [200, 409], f"双路未分胜负：{statuses}"

    # 封存正式册零增（仅首响者一册）
    after = store.fetch_one("SELECT COUNT(*) AS c FROM sb_brine_seal")["c"]
    assert after - before == 1, f"败方未回滚：正式册净增 {after - before} 册"
    rows = store.fetch_all(
        "SELECT * FROM sb_brine_seal WHERE evap_reading_id=? AND status='sealed'",
        (evap_id,),
    )
    assert len(rows) == 1, "同一采集双裂并入正式册"
    winner = rows[0]

    # 铜铃首响时刻入编年，且仅首响一录
    seals = store.fetch_all("SELECT * FROM sb_audit_trail WHERE action='brine_seal'")
    assert len(seals) == 1, "编年出现双响并录"
    detail = json.loads(seals[0]["detail_json"])
    assert detail["seal_code"] == winner["seal_code"]
    assert seals[0]["logged_at"] == winner["sealed_at"]

    # 次响不得并列入册，但须分别编号归档（编年留痕）
    rejects = store.fetch_all(
        "SELECT * FROM sb_audit_trail WHERE action='seal_token_rejected'"
    )
    assert len(rejects) == 1, "次响双裂封条未分别编号归档"
    rej = json.loads(rejects[0]["detail_json"])
    assert rej["evap_reading_id"] == evap_id
    assert rej["attempt_code"] != winner["seal_code"]

    # 令牌柜仅首响者一牌，编号与正式册一致
    locks = store.fetch_all(
        "SELECT * FROM sb_resource_lock WHERE resource_key=?",
        (SEAL_TOKEN_KEY.format(evap_id=evap_id),),
    )
    assert len(locks) == 1
    assert winner["seal_code"] in locks[0]["holder"]
