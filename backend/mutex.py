"""写路径资源锁，避免并发扣坨争用。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore


class ResourceMutex(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def _parse_iso(self, value: str) -> datetime:
        if value.endswith("Z"):
            value = value[:-1]
        return datetime.fromisoformat(value)

    def acquire_in_tx(
        self,
        conn: sqlite3.Connection,
        resource_key: str,
        holder: str,
        ttl_seconds: int = 30,
    ) -> bool:
        """在调用方既有事务内占锁，随同事务一并提交或回滚。"""
        now = datetime.utcnow()
        expires = now + timedelta(seconds=ttl_seconds)
        now_s = now.replace(microsecond=0).isoformat() + "Z"
        exp_s = expires.replace(microsecond=0).isoformat() + "Z"
        row = conn.execute(
            "SELECT holder, expires_at FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        ).fetchone()
        if row:
            exp = self._parse_iso(row["expires_at"])
            if exp > now and row["holder"] != holder:
                return False
        conn.execute(
            """
            INSERT INTO sb_resource_lock(resource_key, holder, acquired_at, expires_at)
            VALUES (?,?,?,?)
            ON CONFLICT(resource_key) DO UPDATE SET
                holder=excluded.holder,
                acquired_at=excluded.acquired_at,
                expires_at=excluded.expires_at
            """,
            (resource_key, holder, now_s, exp_s),
        )
        return True

    def acquire(self, resource_key: str, holder: str, ttl_seconds: int = 30) -> bool:
        with self.store.transaction() as conn:
            return self.acquire_in_tx(conn, resource_key, holder, ttl_seconds)

    def release(self, resource_key: str, holder: str) -> bool:
        row = self.store.fetch_one(
            "SELECT holder FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        if not row or row["holder"] != holder:
            return False
        self.store.execute("DELETE FROM sb_resource_lock WHERE resource_key=?", (resource_key,))
        return True

    def force_release(self, resource_key: str) -> bool:
        """不校验持有者强制还牌（如作废封存后释放令牌柜卡位）。"""
        with self.store.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sb_resource_lock WHERE resource_key=?",
                (resource_key,),
            )
            return cur.rowcount > 0

    def sweep_expired(self) -> int:
        now_s = self.store.now_iso()
        with self.store.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sb_resource_lock WHERE expires_at < ?",
                (now_s,),
            )
            return cur.rowcount

    def status(self, resource_key: str) -> Optional[dict]:
        row = self.store.fetch_one(
            "SELECT resource_key, holder, acquired_at, expires_at FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        return row