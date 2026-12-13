"""V4 多租户认证与 RBAC 权限控制（兼容 API Key / OIDC SSO JWT 扩展）。"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Optional

VALID_ROLES = ("admin", "reviewer", "researcher", "viewer")
VALID_PRIVACY_POLICIES = ("strict_local", "hybrid_redacted", "cloud_standard")
VALID_RETENTION_MODES = ("ephemeral", "short_term", "institutional")


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    user_id: str
    role: str = "researcher"                # admin | reviewer | researcher | viewer
    privacy_policy: str = "hybrid_redacted" # strict_local | hybrid_redacted | cloud_standard
    retention_mode: str = "ephemeral"       # ephemeral | short_term | institutional
    quota_daily_jobs: int = 100
    display_name: str = ""

    def can_submit_job(self) -> bool:
        return self.role in ("admin", "reviewer", "researcher")

    def can_annotate(self) -> bool:
        return self.role in ("admin", "reviewer", "researcher")

    def can_view_audit_ledger(self) -> bool:
        return self.role in ("admin", "reviewer")


class AuthRegistry:
    """租户凭证注册表（生产环境可替换为 OIDC/LDAP/PostgreSQL 驱动）。"""

    def __init__(self) -> None:
        self._tokens: dict[str, TenantContext] = {}
        # 内置演示与双模联调用凭证（覆盖 SaaS 期刊审稿租户 + 院所严格离线私有租户）
        self.register_token(
            "p2l-saas-demo-key",
            TenantContext(
                tenant_id="tenant-journal-saas",
                user_id="reviewer-01",
                role="reviewer",
                privacy_policy="hybrid_redacted",
                retention_mode="ephemeral",
                quota_daily_jobs=200,
                display_name="高校/期刊审稿租户（SaaS 零留存）",
            ),
        )
        self.register_token(
            "p2l-private-inst-key",
            TenantContext(
                tenant_id="tenant-pharma-private",
                user_id="admin-lab-01",
                role="admin",
                privacy_policy="strict_local",
                retention_mode="institutional",
                quota_daily_jobs=500,
                display_name="生物医药研发中心（内网私有化·禁出公网）",
            ),
        )
        self.register_token(
            "p2l-viewer-demo-key",
            TenantContext(
                tenant_id="tenant-journal-saas",
                user_id="observer-01",
                role="viewer",
                privacy_policy="hybrid_redacted",
                retention_mode="ephemeral",
                quota_daily_jobs=0,
                display_name="只读审计观察员",
            ),
        )

    def register_token(self, token: str, ctx: TenantContext) -> None:
        self._tokens[token] = ctx

    def authenticate(self, auth_header: Optional[str], api_key_header: Optional[str] = None) -> Optional[TenantContext]:
        raw = (api_key_header or "").strip()
        if not raw and auth_header:
            h = auth_header.strip()
            if h.lower().startswith("bearer "):
                raw = h[7:].strip()
            else:
                raw = h
        if not raw:
            return None
        # 定时安全比对，防侧信道探测
        for tok, ctx in self._tokens.items():
            if hmac.compare_digest(raw, tok):
                return ctx
        return None


def assert_tenant_owns(ctx: TenantContext, resource_tenant_id: str) -> None:
    """硬租户边界校验：禁止跨租户读取/修改/销毁任何科研稿件与审计结果。"""
    if ctx.tenant_id != resource_tenant_id:
        raise PermissionError(
            f"跨租户越权访问被拒绝：当前租户 `{ctx.tenant_id}` 无权访问 `{resource_tenant_id}` 的资源"
        )
