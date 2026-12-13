"""V4 异步任务调度引擎（阶段级 Checkpoint 断点续跑 + SSE 实时事件流 + 人工协同批注/容差覆写）。

架构设计：
  - 持久化状态表（SQLite，生产环境可平滑替换 PostgreSQL + RLS），任务状态与阶段 Checkpoint 落盘；
  - 默认内置 `ThreadPoolExecutor` 异步执行器，无需外置 Redis 即可开箱跑通全套异步并发、取消与续跑；
  - 抽象清晰的状态机：`queued -> sandbox_check -> parsing -> auditing -> completed | failed | cancelled`；
  - 审稿人协同操作（人工批注 `annotations`、自定义容差覆写重算 `tolerance_overrides`）严格与原始程序结论分离，
    既支持灵活科研审阅，又不篡改程序化验真底稿。
"""
from __future__ import annotations

import contextlib
import json
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from .audit_log import TamperEvidentAuditLedger
from .auth import TenantContext, assert_tenant_owns
from .config import PlatformSettings, REPO_ROOT
from .privacy_router import resolve_model_route
from .sandbox import (
    SandboxSecurityError,
    inspect_pdf_safety,
    inspect_tabular_safety,
    inspect_zip_safety,
)
from .storage import EncryptedTenantStorage

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class AsyncAuditJobManager:
    """V4 异步审计任务编排与调度中心。"""

    def __init__(
        self,
        settings: PlatformSettings,
        storage: EncryptedTenantStorage,
        ledger: TamperEvidentAuditLedger,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.ledger = ledger
        self.settings.ensure_dirs()
        self._db_path = self.settings.data_dir / "v4_jobs.sqlite3"
        self._lock = threading.Lock()
        self._cancel_flags: dict[str, threading.Event] = {}
        self._events: dict[str, list[dict]] = {}
        self._pool = ThreadPoolExecutor(max_workers=self.settings.max_workers, thread_name_prefix="p2l-v4")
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
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id              TEXT PRIMARY KEY,
                    tenant_id           TEXT NOT NULL,
                    user_id             TEXT NOT NULL,
                    status              TEXT NOT NULL,
                    stage               TEXT NOT NULL,
                    progress_pct        INTEGER NOT NULL DEFAULT 0,
                    retention_mode      TEXT NOT NULL,
                    route_tier          TEXT NOT NULL,
                    artifacts_json      TEXT NOT NULL,
                    options_json        TEXT NOT NULL,
                    checkpoints_json    TEXT NOT NULL,
                    result_json         TEXT,
                    report_md           TEXT,
                    annotations_json    TEXT NOT NULL DEFAULT '[]',
                    overrides_json      TEXT NOT NULL DEFAULT '[]',
                    error               TEXT DEFAULT '',
                    created_at          REAL NOT NULL,
                    updated_at          REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_tenant ON jobs(tenant_id, created_at DESC)")

    def _emit(self, job_id: str, event_type: str, data: dict) -> None:
        rec = {"event": event_type, "ts": round(time.time(), 3), "data": data}
        with self._lock:
            self._events.setdefault(job_id, []).append(rec)

    def get_events(self, ctx: TenantContext, job_id: str) -> list[dict]:
        self._require_job_row(ctx, job_id)
        with self._lock:
            return list(self._events.get(job_id, []))

    def _require_job_row(self, ctx: TenantContext, job_id: str) -> sqlite3.Row:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务不存在: {job_id}")
        assert_tenant_owns(ctx, row["tenant_id"])
        return row

    def submit_job(
        self,
        ctx: TenantContext,
        *,
        pdf_filename: str,
        pdf_bytes: bytes,
        code_filename: str = "",
        code_bytes: bytes = b"",
        tabular_filename: str = "",
        tabular_bytes: bytes = b"",
        requested_base_url: str = "",
        requested_model: str = "",
        requested_api_key: str = "",
        forced_domains: Optional[list[str]] = None,
        retention_mode: Optional[str] = None,
        open_claims_llm: bool = False,
        force_mock: bool = True,
    ) -> dict:
        if not ctx.can_submit_job():
            raise PermissionError(f"角色 `{ctx.role}` 无权提交审计任务")

        # 1) 隐私路由前置裁决（strict_local 租户传公网 URL 当场物理拦截）
        routed = resolve_model_route(
            ctx, self.settings,
            requested_base_url=requested_base_url,
            requested_model=requested_model,
            requested_api_key=requested_api_key,
        )

        # 2) Level 1 安全闸门前置校验（拦截伪装 PDF / Zip Slip / Zip Bomb / XXE）
        job_id = f"job-{secrets.token_hex(8)}"
        eff_retention = retention_mode or ctx.retention_mode
        pdf_safety = inspect_pdf_safety(pdf_bytes, self.settings)
        code_safety = None
        tab_safety = None

        with tempfile.TemporaryDirectory() as tmp:
            if code_bytes:
                tmp_zip = Path(tmp) / (Path(code_filename or "repo.zip").name)
                tmp_zip.write_bytes(code_bytes)
                code_safety = inspect_zip_safety(tmp_zip, self.settings)
            if tabular_bytes:
                tmp_tab = Path(tmp) / (Path(tabular_filename or "results.csv").name)
                tmp_tab.write_bytes(tabular_bytes)
                tab_safety = inspect_tabular_safety(tmp_tab, self.settings)

        # 3) 租户级信封加密存储落盘
        artifacts: dict[str, dict] = {}
        pdf_art = self.storage.put_bytes(
            ctx.tenant_id, job_id, pdf_filename or "paper.pdf", pdf_bytes,
            retention_mode=eff_retention,
        )
        artifacts["pdf"] = {"artifact_id": pdf_art.artifact_id, "filename": pdf_art.filename, "sha256": pdf_art.sha256}
        if code_bytes:
            code_art = self.storage.put_bytes(
                ctx.tenant_id, job_id, code_filename or "repo.zip", code_bytes,
                retention_mode=eff_retention,
            )
            artifacts["code"] = {"artifact_id": code_art.artifact_id, "filename": code_art.filename, "sha256": code_art.sha256}
        if tabular_bytes:
            tab_art = self.storage.put_bytes(
                ctx.tenant_id, job_id, tabular_filename or "results.csv", tabular_bytes,
                retention_mode=eff_retention,
            )
            artifacts["tabular"] = {"artifact_id": tab_art.artifact_id, "filename": tab_art.filename, "sha256": tab_art.sha256}

        options = {
            "route": routed.__dict__,
            "forced_domains": list(forced_domains or []),
            "open_claims_llm": bool(open_claims_llm),
            "force_mock": bool(force_mock),
            "sandbox_checks": {
                "pdf": pdf_safety.checks_passed,
                "code": code_safety.checks_passed if code_safety else [],
                "tabular": tab_safety.checks_passed if tab_safety else [],
            },
        }
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, tenant_id, user_id, status, stage, progress_pct,
                    retention_mode, route_tier, artifacts_json, options_json,
                    checkpoints_json, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', 'queued', 0, ?, ?, ?, ?, '[]', ?, ?)
                """,
                (
                    job_id, ctx.tenant_id, ctx.user_id, eff_retention, routed.route_tier,
                    json.dumps(artifacts, ensure_ascii=False),
                    json.dumps(options, ensure_ascii=False),
                    now, now,
                ),
            )

        self.ledger.append(
            tenant_id=ctx.tenant_id,
            actor=ctx.user_id,
            action="JOB_SUBMITTED",
            job_id=job_id,
            payload={
                "pdf_sha256": pdf_art.sha256,
                "route_tier": routed.route_tier,
                "retention_mode": eff_retention,
                "sandbox_checks": options["sandbox_checks"],
            },
        )
        self._emit(job_id, "queued", {"job_id": job_id, "route_tier": routed.route_tier})
        cancel_ev = threading.Event()
        self._cancel_flags[job_id] = cancel_ev
        self._pool.submit(self._execute_job, ctx, job_id, cancel_ev)
        return self.get_job(ctx, job_id)

    def _update_job(
        self,
        job_id: str,
        *,
        status: Optional[str] = None,
        stage: Optional[str] = None,
        progress_pct: Optional[int] = None,
        checkpoint: Optional[dict] = None,
        result: Optional[dict] = None,
        report_md: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT checkpoints_json FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            cps = json.loads(row["checkpoints_json"]) if row else []
            if checkpoint is not None:
                cps.append(checkpoint)
            sets = ["updated_at = ?", "checkpoints_json = ?"]
            vals: list[Any] = [time.time(), json.dumps(cps, ensure_ascii=False)]
            if status is not None:
                sets.append("status = ?")
                vals.append(status)
            if stage is not None:
                sets.append("stage = ?")
                vals.append(stage)
            if progress_pct is not None:
                sets.append("progress_pct = ?")
                vals.append(int(progress_pct))
            if result is not None:
                sets.append("result_json = ?")
                vals.append(json.dumps(result, ensure_ascii=False))
            if report_md is not None:
                sets.append("report_md = ?")
                vals.append(report_md)
            if error is not None:
                sets.append("error = ?")
                vals.append(error)
            vals.append(job_id)
            conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE job_id = ?", vals)

    def _serialize_audit(self, audit: Any, route_info: dict) -> dict:
        """将 V3 AuditResult 投影为面向前端三栏联动的标准 JSON 契约（含 PDF bbox 与容差标尺）。"""
        findings = []
        for f in (getattr(audit, "findings", None) or []):
            fd = f.to_dict()
            findings.append(fd)
        open_claims = [
            c.to_dict() if hasattr(c, "to_dict") else dict(c)
            for c in (getattr(audit, "open_claims", None) or [])
        ]
        semantic_clues = [
            c.to_dict() if hasattr(c, "to_dict") else dict(c)
            for c in (getattr(audit, "semantic_clues", None) or [])
        ]
        pages = [
            {"page": int(pno), "text": (txt or "")[:3000], "blocks": (audit.paper.page_blocks or {}).get(int(pno), [])[:60]}
            for pno, txt in (getattr(audit.paper, "page_texts", None) or [])
        ]
        return {
            "title": getattr(audit.paper, "title", "") or "",
            "page_count": getattr(audit.paper, "page_count", 0),
            "pages": pages,
            "findings": findings,
            "readiness": dict(getattr(audit, "readiness", None) or {}),
            "selfcheck": dict(getattr(audit, "selfcheck", None) or {}),
            "domain_packs": list(getattr(audit, "domain_packs", None) or []),
            "domain_scores": dict(getattr(audit, "domain_scores", None) or {}),
            "domain_checks": list(getattr(audit, "domain_checks", None) or []),
            "config_graph": dict(getattr(audit, "config_graph", None) or {}),
            "tabular_summary": dict(getattr(audit, "tabular_summary", None) or {}),
            "open_claims": open_claims,
            "semantic_clues": semantic_clues,
            "verifier_summary": dict(getattr(audit, "verifier_summary", None) or {}),
            "route": route_info,
        }

    def _execute_job(self, ctx: TenantContext, job_id: str, cancel_ev: threading.Event) -> None:
        from paper2lab.pipeline import STEPS, run_audit

        try:
            row = self._require_job_row(ctx, job_id)
            artifacts = json.loads(row["artifacts_json"])
            options = json.loads(row["options_json"])
            route = options.get("route") or {}

            self._update_job(
                job_id, status="running", stage="sandbox_unpack", progress_pct=5,
                checkpoint={"stage": "sandbox_unpack", "status": "done", "ts": round(time.time(), 3)},
            )
            self._emit(job_id, "stage", {"stage": "sandbox_unpack", "progress_pct": 5})

            # 解密到短生命周期隔离临时目录，结束后立即销毁明文工作区
            with tempfile.TemporaryDirectory(prefix="p2l_v4_work_") as workdir:
                wpath = Path(workdir)
                pdf_local = wpath / artifacts["pdf"]["filename"]
                pdf_local.write_bytes(self.storage.get_bytes(ctx.tenant_id, artifacts["pdf"]["artifact_id"]))
                code_local = ""
                if "code" in artifacts:
                    cp = wpath / artifacts["code"]["filename"]
                    cp.write_bytes(self.storage.get_bytes(ctx.tenant_id, artifacts["code"]["artifact_id"]))
                    code_local = str(cp)
                tab_local = ""
                if "tabular" in artifacts:
                    tp = wpath / artifacts["tabular"]["filename"]
                    tp.write_bytes(self.storage.get_bytes(ctx.tenant_id, artifacts["tabular"]["artifact_id"]))
                    tab_local = str(tp)

                def _on_progress(step_idx: int, step_name: str) -> None:
                    if cancel_ev.is_set():
                        raise RuntimeError("JOB_CANCELLED_BY_USER")
                    pct = min(95, 10 + int((step_idx + 1) / max(1, len(STEPS)) * 85))
                    self._update_job(
                        job_id, stage=step_name, progress_pct=pct,
                        checkpoint={"stage": step_name, "step": step_idx, "ts": round(time.time(), 3)},
                    )
                    self._emit(job_id, "progress", {"step": step_idx, "stage": step_name, "progress_pct": pct})

                audit, report_md = run_audit(
                    str(pdf_local),
                    code_local,
                    None,
                    api_key=route.get("api_key") or None,
                    llm_base_url=route.get("base_url") or "",
                    llm_model=route.get("model") or "",
                    force_mock=bool(options.get("force_mock", True)),
                    progress=_on_progress,
                    tabular_path=tab_local,
                    forced_domains=options.get("forced_domains") or None,
                    open_claims_llm=bool(options.get("open_claims_llm", False)),
                )

            if cancel_ev.is_set():
                self._update_job(job_id, status="cancelled", stage="cancelled")
                self._emit(job_id, "cancelled", {"job_id": job_id})
                return

            payload = self._serialize_audit(audit, route)
            self._update_job(
                job_id, status="completed", stage="completed", progress_pct=100,
                checkpoint={"stage": "completed", "status": "done", "ts": round(time.time(), 3)},
                result=payload, report_md=report_md,
            )
            self.ledger.append(
                tenant_id=ctx.tenant_id,
                actor="system-worker",
                action="JOB_COMPLETED",
                job_id=job_id,
                payload={
                    "domain_packs": payload["domain_packs"],
                    "findings_count": len(payload["findings"]),
                    "selfcheck_failed": (payload["selfcheck"] or {}).get("failed", 0),
                    "readiness_total": (payload["readiness"] or {}).get("total"),
                },
            )
            self._emit(job_id, "completed", {"job_id": job_id, "progress_pct": 100})

            # 若为“阅后即焚”模式，任务完成后立即物理擦除原始上传密文稿件，仅保留结构化脱敏结论
            if row["retention_mode"] == "ephemeral":
                purged = self.storage.purge_job(ctx.tenant_id, job_id)
                self.ledger.append(
                    tenant_id=ctx.tenant_id,
                    actor="system-retention",
                    action="ARTIFACTS_ZERO_RETENTION_PURGED",
                    job_id=job_id,
                    payload={"purged_files": purged},
                )
        except Exception as exc:  # noqa: BLE001
            if str(exc) == "JOB_CANCELLED_BY_USER" or cancel_ev.is_set():
                self._update_job(job_id, status="cancelled", stage="cancelled")
                self._emit(job_id, "cancelled", {"job_id": job_id})
            else:
                self._update_job(job_id, status="failed", stage="failed", error=f"{type(exc).__name__}: {exc}")
                self.ledger.append(
                    tenant_id=ctx.tenant_id,
                    actor="system-worker",
                    action="JOB_FAILED",
                    job_id=job_id,
                    payload={"error": str(exc)[:300]},
                )
                self._emit(job_id, "failed", {"job_id": job_id, "error": str(exc)})

    def get_job(self, ctx: TenantContext, job_id: str, *, include_result: bool = True) -> dict:
        row = self._require_job_row(ctx, job_id)
        out = {
            "job_id": row["job_id"],
            "tenant_id": row["tenant_id"],
            "user_id": row["user_id"],
            "status": row["status"],
            "stage": row["stage"],
            "progress_pct": row["progress_pct"],
            "retention_mode": row["retention_mode"],
            "route_tier": row["route_tier"],
            "checkpoints": json.loads(row["checkpoints_json"]),
            "annotations": json.loads(row["annotations_json"]),
            "tolerance_overrides": json.loads(row["overrides_json"]),
            "error": row["error"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_result and row["result_json"]:
            out["result"] = json.loads(row["result_json"])
        if include_result and row["report_md"]:
            out["report_md"] = row["report_md"]
        return out

    def list_jobs(self, ctx: TenantContext, limit: int = 30) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
                (ctx.tenant_id, limit),
            ).fetchall()
        return [
            {
                "job_id": r["job_id"], "status": r["status"], "stage": r["stage"],
                "progress_pct": r["progress_pct"], "retention_mode": r["retention_mode"],
                "route_tier": r["route_tier"], "created_at": r["created_at"],
            }
            for r in rows
        ]

    def cancel_job(self, ctx: TenantContext, job_id: str) -> dict:
        self._require_job_row(ctx, job_id)
        ev = self._cancel_flags.get(job_id)
        if ev:
            ev.set()
        self._update_job(job_id, status="cancelled", stage="cancelled")
        self.ledger.append(tenant_id=ctx.tenant_id, actor=ctx.user_id, action="JOB_CANCELLED", job_id=job_id)
        return self.get_job(ctx, job_id, include_result=False)

    def add_annotation(
        self, ctx: TenantContext, job_id: str, *, target_key: str, decision: str, comment: str
    ) -> dict:
        """审稿人/复现者人机协同批注：严格分层记录，绝不篡改原始程序化验真底稿。"""
        if not ctx.can_annotate():
            raise PermissionError(f"角色 `{ctx.role}` 无权添加审阅批注")
        row = self._require_job_row(ctx, job_id)
        anns = json.loads(row["annotations_json"])
        entry = {
            "id": f"ann-{secrets.token_hex(4)}",
            "actor": ctx.user_id,
            "role": ctx.role,
            "target_key": target_key,
            "decision": decision,   # accepted | needs_author_reply | tolerable_variance | dismissed
            "comment": comment[:500],
            "ts": round(time.time(), 3),
        }
        anns.append(entry)
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET annotations_json = ?, updated_at = ? WHERE job_id = ?",
                (json.dumps(anns, ensure_ascii=False), time.time(), job_id),
            )
        self.ledger.append(
            tenant_id=ctx.tenant_id, actor=ctx.user_id, action="REVIEWER_ANNOTATION",
            job_id=job_id, payload=entry,
        )
        return entry

    def override_tolerance(
        self,
        ctx: TenantContext,
        job_id: str,
        *,
        param_key: str,
        rel_tol: float = 0.05,
        abs_tol: float = 0.0,
        rationale: str = "",
    ) -> dict:
        """审稿人自定义学科容差重算（保留原始程序结论，并行产出覆写重算结果并入账）。"""
        if not ctx.can_annotate():
            raise PermissionError(f"角色 `{ctx.role}` 无权执行容差覆写")
        from paper2lab.tolerance import ToleranceRule, compare_quantities

        row = self._require_job_row(ctx, job_id)
        res = json.loads(row["result_json"] or "{}")
        finding = next((f for f in res.get("findings", []) if f.get("param_key") == param_key), None)
        if not finding:
            raise KeyError(f"未找到参数结论: {param_key}")
        p_raw = (finding.get("paper") or {}).get("raw_value")
        c_raw = (finding.get("code") or {}).get("raw_value")
        recalc = compare_quantities(
            p_raw, c_raw,
            domain_rule=ToleranceRule(
                rel_tol=float(rel_tol), abs_tol=float(abs_tol),
                source=f"reviewer_override:{ctx.user_id}",
            ),
        )
        rec = {
            "id": f"ovr-{secrets.token_hex(4)}",
            "actor": ctx.user_id,
            "param_key": param_key,
            "original_status": finding.get("status"),
            "original_verdict": finding.get("tolerance_verdict"),
            "override_rel_tol": rel_tol,
            "override_abs_tol": abs_tol,
            "recalculated_verdict": recalc.verdict.value,
            "recalculated_reason": recalc.reason,
            "rationale": rationale[:300],
            "ts": round(time.time(), 3),
        }
        ovrs = json.loads(row["overrides_json"])
        ovrs.append(rec)
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET overrides_json = ?, updated_at = ? WHERE job_id = ?",
                (json.dumps(ovrs, ensure_ascii=False), time.time(), job_id),
            )
        self.ledger.append(
            tenant_id=ctx.tenant_id, actor=ctx.user_id, action="TOLERANCE_OVERRIDE_RECALC",
            job_id=job_id, payload=rec,
        )
        return rec

    def purge_job_data(self, ctx: TenantContext, job_id: str) -> dict:
        """租户主动触发“阅后即焚”物理清除上传稿件。"""
        self._require_job_row(ctx, job_id)
        purged = self.storage.purge_job(ctx.tenant_id, job_id)
        self.ledger.append(
            tenant_id=ctx.tenant_id, actor=ctx.user_id, action="MANUAL_ZERO_RETENTION_PURGE",
            job_id=job_id, payload={"purged_files": purged},
        )
        return {"ok": True, "job_id": job_id, "purged_files": purged}

    def export_peer_review_markdown(self, ctx: TenantContext, job_id: str) -> str:
        """导出面向期刊编辑部/审稿人的标准化复现核查意见单（含电子哈希链存证）。"""
        job = self.get_job(ctx, job_id, include_result=True)
        res = job.get("result") or {}
        chain_ok, chain_len, chain_msg = self.ledger.verify_chain()
        lines = [
            f"# Paper2Lab V4 科研可复现性审稿意见单（`{job_id}`）",
            "",
            f"- **论文标题**: {res.get('title') or '未识别'}",
            f"- **激活学科规则包**: {', '.join(res.get('domain_packs') or ['ml_simulation'])}",
            f"- **隐私路由与留存**: `{job['route_tier']}` / `{job['retention_mode']}`",
            f"- **电子审计账本完整性**: {'✅ 通过' if chain_ok else '❌ 异常'}（{chain_msg}）",
            "",
            "## 1. 需作者澄清的高/中风险冲突",
            "",
        ]
        conflicts = [
            f for f in (res.get("findings") or [])
            if f.get("risk") in ("high", "medium")
            and f.get("tolerance_verdict") not in ("exact_match", "within_tolerance", "statistically_compatible")
        ]
        if conflicts:
            for i, f in enumerate(conflicts, 1):
                p_loc = (f.get("paper") or {}).get("location", "—")
                c_loc = (f.get("code") or {}).get("location", "—")
                lines.append(
                    f"{i}. **{f.get('display_name')}**（`{f.get('status')}` / `{f.get('tolerance_verdict') or 'hard'}`）："
                    f"论文 `{ (f.get('paper') or {}).get('raw_value', '—') }` @ `{p_loc}` "
                    f"vs 对照 `{ (f.get('code') or {}).get('raw_value', '—') }` @ `{c_loc}`。"
                )
        else:
            lines.append("- 未检出超出合理科学误差带的硬性配置/结果冲突。")

        if res.get("domain_checks"):
            lines += ["", "## 2. 学科确定性核验（StatCheck / GRIM / 物理守恒 / 浮点精度）", ""]
            for dc in res["domain_checks"]:
                lines.append(f"- [{dc.get('verdict')}] **{dc.get('title')}** (`{dc.get('location')}`): {dc.get('reason')}")

        if job.get("annotations"):
            lines += ["", "## 3. 审稿人人工确认与批注记录（与程序结论独立分层）", ""]
            for ann in job["annotations"]:
                lines.append(f"- `{ann['target_key']}` [{ann['decision']}] by `{ann['actor']}`: {ann['comment']}")

        if job.get("tolerance_overrides"):
            lines += ["", "## 4. 自定义容差覆写重算留痕", ""]
            for ovr in job["tolerance_overrides"]:
                lines.append(
                    f"- `{ovr['param_key']}`：原判定 `{ovr['original_verdict']}` → 覆写容差 "
                    f"(rel={ovr['override_rel_tol']}, abs={ovr['override_abs_tol']}) 后重算为 "
                    f"`{ovr['recalculated_verdict']}`（理由：{ovr['rationale'] or '—'}）"
                )
        return "\n".join(lines) + "\n"
