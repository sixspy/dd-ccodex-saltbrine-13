"""saltbrine-13 · 失败测乙：盯卤度封存页双持有者假绿。

乙侧观察口径：双裂封条一旦入册，卤度封存服务必须显式上报冲突，
卤度封存页必须渲染冲突警示；把两名持有者静默渲染为普通已封存
即假绿。假绿分属服务与页两处，单点修不齐。
缺陷期：服务无 holder_conflict/conflicts，页面无警示挂载 —— 本测须见红。
"""
from __future__ import annotations

from conftest import login_writer


def _plant_dual_holders(store) -> int:
    """直插双裂封条：同一采集两名封存持有者（历史缺陷态）。"""
    evap_id = store.execute(
        """
        INSERT INTO sb_evap_reading(pool_code, sampled_at, brix_value, surface_temp_c,
            refract_source, operator_name, humidity_source)
        VALUES ('ZF-F13-YI','2025-12-03T00:00:00Z',22.0,30.0,'manual','竞态','manual')
        """
    )
    for code in ("SEAL-SPLIT-JIA", "SEAL-SPLIT-YI"):
        store.execute(
            """
            INSERT INTO sb_brine_seal(seal_code, evap_reading_id, sealed_at,
                sealed_brix, witness, status)
            VALUES (?, ?, '2025-12-03T01:00:00Z', 22.0, '竞态', 'sealed')
            """,
            (code, evap_id),
        )
    return evap_id


def test_seal_service_flags_dual_holder_conflict(client):
    c, store = client
    login_writer(c)
    evap_id = _plant_dual_holders(store)
    r = c.get("/api/seal/list")
    assert r.status_code == 200
    body = r.json()
    items = [i for i in body["items"] if i["evap_reading_id"] == evap_id]
    assert len(items) == 2
    assert all(i.get("holder_conflict") for i in items), (
        "服务侧假绿：双持有者未逐条标记 holder_conflict"
    )
    conflicts = body.get("conflicts") or []
    hit = [x for x in conflicts if x["evap_reading_id"] == evap_id]
    assert hit, "服务侧假绿：conflicts 未上报双裂卡位"
    assert hit[0]["holders"] == 2


def test_seal_page_renders_dual_holder_warning(client):
    c, _store = client
    html = c.get("/seal").text
    assert 'id="sb-seal-conflict"' in html, "封存页缺少双裂冲突警示挂载点"
    js = c.get("/assets/app.js").text
    assert "holder_conflict" in js, "封存页脚本未消费 holder_conflict 标记"
    assert "sb-seal-conflict" in js, "封存页脚本未渲染双裂冲突警示"
