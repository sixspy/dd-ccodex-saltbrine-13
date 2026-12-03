"""卤度快照封存。"""
from __future__ import annotations

import json
import secrets
from typing import Any, Dict, List, Optional

from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore

#: 封存令牌在令牌柜中的占用时长（秒）
SEAL_TOKEN_TTL_SECONDS = 30


def _gen_seal_code() -> str:
    return "SEAL-" + secrets.token_hex(4).upper()


def seal_token_resource(evap_reading_id: int) -> str:
    """令牌柜卡位：每条蒸发采集对应一枚封存令牌。"""
    return f"seal_token:evap:{evap_reading_id}"


class BrineSealFlow(StoreBindingMixin):
    def __init__(
        self,
        store: Optional[SaltbrineStore] = None,
        policy: Optional[BrinePolicy] = None,
        mutex: Optional[ResourceMutex] = None,
    ) -> None:
        super().__init__(store)
        self._policy_override = policy
        self._mutex_override = mutex

    @property
    def policy(self) -> BrinePolicy:
        if self._policy_override is not None:
            return self._policy_override
        return BrinePolicy(self.store)

    @property
    def mutex(self) -> ResourceMutex:
        if self._mutex_override is not None:
            return self._mutex_override
        return ResourceMutex(self.store)

    def list_seals(self, limit: int = 60) -> List[Dict[str, Any]]:
        rows = self.store.fetch_all(
            """
            SELECT s.*, e.pool_code, e.brix_value AS sampled_brix
            FROM sb_brine_seal s
            JOIN sb_evap_reading e ON e.id=s.evap_reading_id
            ORDER BY s.sealed_at DESC LIMIT ?
            """,
            (limit,),
        )
        holders: Dict[int, int] = {}
        for row in rows:
            if row["status"] == "sealed":
                holders[row["evap_reading_id"]] = holders.get(row["evap_reading_id"], 0) + 1
        for row in rows:
            row["holder_conflict"] = (
                row["status"] == "sealed" and holders.get(row["evap_reading_id"], 0) > 1
            )
        return rows

    def seal_conflicts(self) -> List[Dict[str, Any]]:
        """双裂封条卡位清单：同一采集存在多名封存持有者。"""
        return self.store.fetch_all(
            """
            SELECT evap_reading_id, COUNT(*) AS holders,
                   GROUP_CONCAT(seal_code, ',') AS seal_codes
            FROM sb_brine_seal
            WHERE status='sealed'
            GROUP BY evap_reading_id
            HAVING COUNT(*) > 1
            ORDER BY evap_reading_id
            """
        )

    def get_seal(self, seal_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one(
            """
            SELECT s.*, e.pool_code, e.sampled_at
            FROM sb_brine_seal s
            JOIN sb_evap_reading e ON e.id=s.evap_reading_id
            WHERE s.id=?
            """,
            (seal_id,),
        )

    def seal_reading(self, actor: OperatorProfile, evap_reading_id: int, witness: str) -> Dict[str, Any]:
        evap = self.policy.assert_evap_exists(evap_reading_id)
        if not self.policy.can_seal_brix(evap["brix_value"]):
            raise PolicyViolation("BRIX_LOW", "卤度未达封存门槛，禁止封存快照")
        code = _gen_seal_code()
        sealed_at = self.store.now_iso()
        token_key = seal_token_resource(evap_reading_id)
        # 甲写法：封存令牌单持有者占锁捆进同一数据库事务。
        # 铜铃首响者持令牌入册；次响者整事务回滚，封存正式册零增。
        holder = f"{actor.username}#{code}"
        try:
            with self.store.transaction() as conn:
                if not self.mutex.acquire_in_tx(conn, token_key, holder, SEAL_TOKEN_TTL_SECONDS):
                    raise PolicyViolation(
                        "SEAL_TOKEN_HELD",
                        "封存令牌已有所属，铜铃次响不得并列入册",
                    )
                dup = conn.execute(
                    """
                    SELECT id FROM sb_brine_seal
                    WHERE evap_reading_id=? AND status='sealed'
                    """,
                    (evap_reading_id,),
                ).fetchone()
                if dup:
                    raise PolicyViolation("SEAL_EXISTS", "该采集记录已有封存快照")
                cur = conn.execute(
                    """
                    INSERT INTO sb_brine_seal(
                        seal_code, evap_reading_id, sealed_at, sealed_brix, witness, status
                    ) VALUES (?,?,?,?,?, 'sealed')
                    """,
                    (code, evap_reading_id, sealed_at, evap["brix_value"], witness or actor.display_name),
                )
                sid = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO sb_audit_trail(action, entity, entity_id, actor, detail_json, logged_at)
                    VALUES (?,?,?,?,?,?)
                    """,
                    (
                        "brine_seal",
                        "brine_seal",
                        sid,
                        actor.username,
                        json.dumps(
                            {
                                "seal_code": code,
                                "brix": evap["brix_value"],
                                "token": token_key,
                            },
                            ensure_ascii=False,
                        ),
                        sealed_at,
                    ),
                )
        except PolicyViolation as exc:
            if exc.code == "SEAL_TOKEN_HELD":
                # 次响不得并列入册，但双裂封条须分别编号归档（编年留痕）。
                self.store.audit(
                    "seal_token_rejected",
                    "seal_token",
                    None,
                    actor.username,
                    {
                        "token": token_key,
                        "attempt_code": code,
                        "evap_reading_id": evap_reading_id,
                        "reason": exc.code,
                    },
                )
            raise
        return self.get_seal(sid) or {}

    def void_seal(self, actor: OperatorProfile, seal_id: int, reason: str) -> Dict[str, Any]:
        seal = self.get_seal(seal_id)
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "快照不存在")
        if seal["status"] != "sealed":
            raise PolicyViolation("SEAL_VOID", "快照已作废")
        grade = self.store.fetch_one(
            "SELECT id FROM sb_crystal_grade WHERE brine_seal_id=? AND voided=0",
            (seal_id,),
        )
        if grade:
            raise PolicyViolation("SEAL_HAS_GRADE", "已关联分级证，禁止作废封存")
        self.store.execute(
            "UPDATE sb_brine_seal SET status='void' WHERE id=?",
            (seal_id,),
        )
        # 作废即还牌：释放该采集的封存令牌卡位，允许后续重新封存。
        self.mutex.force_release(seal_token_resource(seal["evap_reading_id"]))
        self.store.audit(
            "void_seal",
            "brine_seal",
            seal_id,
            actor.username,
            {"reason": reason},
        )
        return self.get_seal(seal_id) or {}
