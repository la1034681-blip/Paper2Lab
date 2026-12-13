"""Paper2Lab V4 商用级 ASGI 控制面网关（Starlette + Pydantic + SSE + 多租户合规）。

启动命令:
    uvicorn v4_platform.backend.app.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Optional

from pydantic import BaseModel, Field
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route

from .audit_log import TamperEvidentAuditLedger
from .auth import AuthRegistry, TenantContext
from .config import PlatformSettings, REPO_ROOT
from .privacy_router import PrivacyPolicyViolation
from .sandbox import SandboxSecurityError
from .storage import EncryptedTenantStorage
from .workbench_html import WORKBENCH_HTML
from .worker import AsyncAuditJobManager

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class AnnotationRequest(BaseModel):
    target_key: str = Field(..., min_length=1)
    decision: str = Field(..., pattern="^(accepted|needs_author_reply|tolerable_variance|dismissed)$")
    comment: str = ""


class ToleranceOverrideRequest(BaseModel):
    param_key: str = Field(..., min_length=1)
    rel_tol: float = Field(0.05, ge=0.0, le=1.0)
    abs_tol: float = Field(0.0, ge=0.0)
    rationale: str = ""


class ToleranceCompareRequest(BaseModel):
    paper_value: str
    actual_value: str
    domain: str = "ml_simulation"
    param_key: str = "metric"
    empirical_samples: Optional[list[float]] = None
    conditions_paper: Optional[dict[str, Any]] = None
    conditions_actual: Optional[dict[str, Any]] = None


def create_app(settings: Optional[PlatformSettings] = None) -> Starlette:
    cfg = settings or PlatformSettings()
    cfg.ensure_dirs()
    auth = AuthRegistry()
    storage = EncryptedTenantStorage(cfg)
    ledger = TamperEvidentAuditLedger(cfg.data_dir / "audit_ledger.sqlite3")
    manager = AsyncAuditJobManager(cfg, storage, ledger)

    def _auth_ctx(request: Request) -> TenantContext:
        ctx = auth.authenticate(
            request.headers.get("authorization"),
            request.headers.get("x-api-key"),
        )
        if ctx is None:
            raise PermissionError("未提供有效的 API Key / Bearer Token")
        return ctx

    async def health(_request: Request) -> JSONResponse:
        ok, count, msg = ledger.verify_chain()
        return JSONResponse({
            "ok": True,
            "service": "paper2lab-v4-control-plane",
            "version": "4.0.0",
            "deploy_mode": cfg.deploy_mode,
            "audit_ledger": {"intact": ok, "entries": count, "message": msg},
        })

    async def workbench(_request: Request) -> HTMLResponse:
        return HTMLResponse(WORKBENCH_HTML)

    async def openapi_spec(_request: Request) -> JSONResponse:
        return JSONResponse({
            "openapi": "3.1.0",
            "info": {"title": "Paper2Lab V4 Commercial Control Plane", "version": "4.0.0"},
            "paths": {
                "/health": {"get": {"summary": "健康检查与防篡改审计账本自检"}},
                "/api/v1/domains": {"get": {"summary": "列出 V3/V4 可插拔学科规则包"}},
                "/api/v1/jobs": {
                    "post": {"summary": "提交异步审计任务（multipart: pdf, code?, tabular?）"},
                    "get": {"summary": "列出当前租户审计任务"},
                },
                "/api/v1/jobs/{job_id}": {"get": {"summary": "获取任务状态、PDF BBox 与柔性容差结论"}},
                "/api/v1/jobs/{job_id}/events": {"get": {"summary": "SSE 实时流式订阅四站进度与验真事件"}},
                "/api/v1/jobs/{job_id}/annotations": {"post": {"summary": "添加审稿人人工确认批注"}},
                "/api/v1/jobs/{job_id}/tolerance-override": {"post": {"summary": "审稿人自定义学科容差重算"}},
                "/api/v1/jobs/{job_id}/purge": {"post": {"summary": "手动触发阅后即焚物理清除原始稿件"}},
                "/api/v1/jobs/{job_id}/peer-review": {"get": {"summary": "导出期刊审稿意见单 Markdown"}},
                "/api/v1/audit-ledger": {"get": {"summary": "查询租户不可篡改电子审计追踪账本"}},
                "/api/v1/tools/tolerance-compare": {"post": {"summary": "无状态科学量纲与四级容差比对"}},
            },
        })

    async def list_domains(_request: Request) -> JSONResponse:
        from paper2lab.domains import DOMAIN_REGISTRY
        return JSONResponse({
            "ok": True,
            "packs": [
                {"id": p.id, "name": p.name, "description": p.description, "guidance": p.claim_guidance()}
                for p in DOMAIN_REGISTRY.all_packs()
            ],
        })

    async def create_job(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            form = await request.form()
            pdf_up = form.get("pdf")
            if pdf_up is None or not hasattr(pdf_up, "read"):
                return JSONResponse({"detail": "缺少必需字段 `pdf`"}, status_code=400)
            pdf_bytes = await pdf_up.read()
            code_up = form.get("code")
            code_bytes = await code_up.read() if (code_up is not None and hasattr(code_up, "read")) else b""
            tab_up = form.get("tabular")
            tab_bytes = await tab_up.read() if (tab_up is not None and hasattr(tab_up, "read")) else b""

            domains_raw = str(form.get("domains") or "").strip()
            forced = [x.strip() for x in domains_raw.split(",") if x.strip()] if domains_raw else None

            job = manager.submit_job(
                ctx,
                pdf_filename=getattr(pdf_up, "filename", "paper.pdf") or "paper.pdf",
                pdf_bytes=pdf_bytes,
                code_filename=getattr(code_up, "filename", "") if code_up else "",
                code_bytes=code_bytes,
                tabular_filename=getattr(tab_up, "filename", "") if tab_up else "",
                tabular_bytes=tab_bytes,
                requested_base_url=str(form.get("llm_base_url") or ""),
                requested_model=str(form.get("llm_model") or ""),
                requested_api_key=str(form.get("llm_api_key") or ""),
                forced_domains=forced,
                retention_mode=str(form.get("retention_mode") or "") or None,
                open_claims_llm=str(form.get("open_claims_llm") or "").lower() in ("1", "true", "yes"),
                force_mock=str(form.get("force_mock") or "true").lower() not in ("0", "false", "no"),
            )
            return JSONResponse(job, status_code=202)
        except PrivacyPolicyViolation as exc:
            return JSONResponse({"detail": str(exc), "code": "PRIVACY_POLICY_BLOCKED"}, status_code=403)
        except SandboxSecurityError as exc:
            return JSONResponse({"detail": str(exc), "code": "SANDBOX_SECURITY_REJECTED"}, status_code=400)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401 if "Token" in str(exc) else 403)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=400)

    async def create_demo_job(request: Request) -> JSONResponse:
        """一键使用内置跨学科演示包发起真实异步审计（方便开箱体验）。"""
        try:
            ctx = _auth_ctx(request)
            pdf_p = REPO_ROOT / "demo" / "crossdomain_paper.pdf"
            csv_p = REPO_ROOT / "demo" / "crossdomain_results.csv"
            if not pdf_p.exists() or not csv_p.exists():
                from tools.make_crossdomain_demo import make_crossdomain_demo
                pdf_p, csv_p = make_crossdomain_demo()
            job = manager.submit_job(
                ctx,
                pdf_filename=pdf_p.name,
                pdf_bytes=pdf_p.read_bytes(),
                tabular_filename=csv_p.name,
                tabular_bytes=csv_p.read_bytes(),
                force_mock=True,
            )
            return JSONResponse(job, status_code=202)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401 if "Token" in str(exc) else 403)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=400)

    async def list_jobs(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            return JSONResponse({"ok": True, "tenant_id": ctx.tenant_id, "jobs": manager.list_jobs(ctx)})
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

    async def get_job(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            job_id = request.path_params["job_id"]
            return JSONResponse(manager.get_job(ctx, job_id, include_result=True))
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403 if "跨租户" in str(exc) else 401)

    async def stream_events(request: Request) -> Any:
        try:
            ctx = _auth_ctx(request)
            job_id = request.path_params["job_id"]
            # 先做一次租户权限校验
            manager.get_job(ctx, job_id, include_result=False)
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403 if "跨租户" in str(exc) else 401)

        async def _gen():
            sent = 0
            for _ in range(120):
                evs = manager.get_events(ctx, job_id)
                while sent < len(evs):
                    ev = evs[sent]
                    sent += 1
                    yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                cur = manager.get_job(ctx, job_id, include_result=False)
                if cur["status"] in ("completed", "failed", "cancelled"):
                    # 终态前再 flush 一次事件队列，避免 worker 在 get_events 与 get_job 之间落盘导致漏推终态事件
                    evs = manager.get_events(ctx, job_id)
                    while sent < len(evs):
                        ev = evs[sent]
                        sent += 1
                        yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                    break
                await asyncio.sleep(0.15)

        return StreamingResponse(_gen(), media_type="text/event-stream")

    async def cancel_job(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            return JSONResponse(manager.cancel_job(ctx, request.path_params["job_id"]))
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)

    async def add_annotation(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            body = AnnotationRequest.model_validate(await request.json())
            rec = manager.add_annotation(
                ctx, request.path_params["job_id"],
                target_key=body.target_key, decision=body.decision, comment=body.comment,
            )
            return JSONResponse(rec, status_code=201)
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"detail": str(exc)}, status_code=422)

    async def override_tolerance(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            body = ToleranceOverrideRequest.model_validate(await request.json())
            rec = manager.override_tolerance(
                ctx, request.path_params["job_id"],
                param_key=body.param_key, rel_tol=body.rel_tol,
                abs_tol=body.abs_tol, rationale=body.rationale,
            )
            return JSONResponse(rec)
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"detail": str(exc)}, status_code=422)

    async def purge_job(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            return JSONResponse(manager.purge_job_data(ctx, request.path_params["job_id"]))
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)

    async def peer_review(request: Request) -> Any:
        try:
            ctx = _auth_ctx(request)
            md = manager.export_peer_review_markdown(ctx, request.path_params["job_id"])
            return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")
        except KeyError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)

    async def get_ledger(request: Request) -> JSONResponse:
        try:
            ctx = _auth_ctx(request)
            if not ctx.can_view_audit_ledger():
                return JSONResponse({"detail": "当前角色无权查看电子审计账本"}, status_code=403)
            ok, total, msg = ledger.verify_chain()
            entries = ledger.list_entries(ctx.tenant_id, job_id=request.query_params.get("job_id", ""))
            return JSONResponse({
                "ok": True,
                "chain_intact": ok,
                "chain_total_entries": total,
                "chain_message": msg,
                "entries": entries,
            })
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

    async def tolerance_compare(request: Request) -> JSONResponse:
        try:
            _auth_ctx(request)
            body = ToleranceCompareRequest.model_validate(await request.json())
            from paper2lab.domains import DOMAIN_REGISTRY
            from paper2lab.models import ClaimType
            from paper2lab.tolerance import ToleranceRule, compare_quantities

            pack = DOMAIN_REGISTRY.get(body.domain)
            rule = pack.tolerance_rule(body.param_key, ClaimType.MEASURED_METRIC) if pack else ToleranceRule()
            res = compare_quantities(
                body.paper_value, body.actual_value,
                empirical_samples=body.empirical_samples,
                domain_rule=rule,
                conditions_paper=body.conditions_paper,
                conditions_actual=body.conditions_actual,
            )
            return JSONResponse({"ok": True, **res.to_dict()})
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"detail": str(exc)}, status_code=422)

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/workbench", workbench, methods=["GET"]),
        Route("/openapi.json", openapi_spec, methods=["GET"]),
        Route("/api/v1/domains", list_domains, methods=["GET"]),
        Route("/api/v1/demo-job", create_demo_job, methods=["POST"]),
        Route("/api/v1/jobs", create_job, methods=["POST"]),
        Route("/api/v1/jobs", list_jobs, methods=["GET"]),
        Route("/api/v1/jobs/{job_id}", get_job, methods=["GET"]),
        Route("/api/v1/jobs/{job_id}/events", stream_events, methods=["GET"]),
        Route("/api/v1/jobs/{job_id}/cancel", cancel_job, methods=["POST"]),
        Route("/api/v1/jobs/{job_id}/annotations", add_annotation, methods=["POST"]),
        Route("/api/v1/jobs/{job_id}/tolerance-override", override_tolerance, methods=["POST"]),
        Route("/api/v1/jobs/{job_id}/purge", purge_job, methods=["POST"]),
        Route("/api/v1/jobs/{job_id}/peer-review", peer_review, methods=["GET"]),
        Route("/api/v1/audit-ledger", get_ledger, methods=["GET"]),
        Route("/api/v1/tools/tolerance-compare", tolerance_compare, methods=["POST"]),
    ]
    app = Starlette(debug=False, routes=routes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 挂载内部引用便于测试与扩展
    app.state.settings = cfg
    app.state.auth = auth
    app.state.storage = storage
    app.state.ledger = ledger
    app.state.manager = manager
    return app


app = create_app()
