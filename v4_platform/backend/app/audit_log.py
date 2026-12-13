"""V4 不可篡改电子审计追踪账本（Append-Only + SHA-256 哈希链）。

对齐科研诚信核查与生物医药/工业研发合规审计（GLP / 21 CFR Part 11 电子记录可追溯原则）：
  - 每次任务提交、沙箱校验、隐私路由裁决、L1-L3 验真完成、人工批注与物理擦除均写入只追加账本；
  - 每条记录通过 `entry_hash = SHA256(prev_hash | seq | ts | tenant | actor | action | job_id | payload)` 链接；
  - 提供 `verify_chain()` 随时检测数据库是否被事后篡改或删行。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

GENESIS_HASH = "0" * 64


class TamperEvidentAuditLedger:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self._db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_ledger (
                    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts           REAL NOT NULL,
                    tenant_id    TEXT NOT NULL,
                    actor        TEXT NOT NULL,
                    action       TEXT NOT NULL,
                    job_id       TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash    TEXT NOT NULL,
                    entry_hash   TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_tenant_job ON audit_ledger(tenant_id, job_id)"
            )

    @staticmethod
    def _compute_hash(
        seq: int, ts: float, tenant_id: str, actor: str,
        action: str, job_id: str, payload_json: str, prev_hash: str,
    ) -> str:
        raw = f"{prev_hash}|{seq}|{ts:.6f}|{tenant_id}|{actor}|{action}|{job_id}|{payload_json}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def append(
        self,
        *,
        tenant_id: str,
        actor: str,
        action: str,
        job_id: str = "",
        payload: Optional[dict[str, Any]] = None,
    ) -> dict:
        payload_json = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT seq, entry_hash FROM audit_ledger ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = row["entry_hash"] if row else GENESIS_HASH
            next_seq = (int(row["seq"]) + 1) if row else 1
            ts = time.time()
            entry_hash = self._compute_hash(
                next_seq, ts, tenant_id, actor, action, job_id, payload_json, prev_hash
            )
            conn.execute(
                """
                INSERT INTO audit_ledger
                    (seq, ts, tenant_id, actor, action, job_id, payload_json, prev_hash, entry_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (next_seq, ts, tenant_id, actor, action, job_id, payload_json, prev_hash, entry_hash),
            )
            return {
                "seq": next_seq, "ts": ts, "tenant_id": tenant_id,
                "actor": actor, "action": action, "job_id": job_id,
                "prev_hash": prev_hash, "entry_hash": entry_hash,
            }

    def list_entries(self, tenant_id: str, *, job_id: str = "", limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM audit_ledger WHERE tenant_id = ? AND job_id = ? ORDER BY seq ASC LIMIT ?",
                    (tenant_id, job_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_ledger WHERE tenant_id = ? ORDER BY seq DESC LIMIT ?",
                    (tenant_id, limit),
                ).fetchall()
            out = []
            for r in rows:
                out.append({
                    "seq": r["seq"], "ts": r["ts"], "tenant_id": r["tenant_id"],
                    "actor": r["actor"], "action": r["action"], "job_id": r["job_id"],
                    "payload": json.loads(r["payload_json"]),
                    "prev_hash": r["prev_hash"], "entry_hash": r["entry_hash"],
                })
            return out

    def verify_chain(self) -> tuple[bool, int, str]:
        """校验全量审计账本哈希链完整性，发现任何事后篡改或跳号立刻报警。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM audit_ledger ORDER BY seq ASC").fetchall()
        expected_prev = GENESIS_HASH
        expected_seq = 1
        for r in rows:
            seq = int(r["seq"])
            if seq != expected_seq:
                return False, seq, f"序列号断裂：期望 {expected_seq}，实际 {seq}（疑似删行）"
            if r["prev_hash"] != expected_prev:
                return False, seq, f"第 {seq} 条 prev_hash 断裂（疑似中间记录被篡改）"
            recalc = self._compute_hash(
                seq, float(r["ts"]), r["tenant_id"], r["actor"],
                r["action"], r["job_id"], r["payload_json"], r["prev_hash"],
            )
            if recalc != r["entry_hash"]:
                return False, seq, f"第 {seq} 条 entry_hash 校验失败（内容被事后篡改）"
            expected_prev = r["entry_hash"]
            expected_seq += 1
        return True, len(rows), f"全链 {len(rows)} 条电子审计记录完整性校验通过"
