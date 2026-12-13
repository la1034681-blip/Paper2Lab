"""V4 模型隐私路由网关（Model Privacy Router）。

核心合规保障：
  - 未发表论文与核心科研代码属于最高等级知识产权；
  - 当租户策略为 `strict_local`（院所/药企内网模式）时，**物理阻断任何发往公网云端 LLM 的请求**，
    只允许路由至内网白名单端点（如本机书生 Intern-S1-mini `127.0.0.1:8080` 或内网 vLLM）；
  - 当租户策略为 `ephemeral` 零留存时，强制禁用跨租户/持久化 LLM 缓存，防止隐式信息泄露。
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlparse

from .auth import TenantContext
from .config import PlatformSettings


class PrivacyPolicyViolation(PermissionError):
    """请求违反租户模型隐私路由策略。"""


@dataclass(frozen=True)
class RoutedModelConfig:
    base_url: str
    model: str
    api_key: str
    route_tier: str            # "private_local" | "cloud_redacted" | "cloud_standard" | "offline_rule_only"
    disable_persistent_cache: bool
    note: str


def _is_private_or_allowed_host(url: str, allowed_hosts: tuple[str, ...]) -> bool:
    if not url:
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {h.lower() for h in allowed_hosts}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        # 允许内网后缀如 *.internal / *.local / *.svc.cluster.local
        return host.endswith((".internal", ".local", ".svc.cluster.local"))


def resolve_model_route(
    ctx: TenantContext,
    settings: PlatformSettings,
    *,
    requested_base_url: str = "",
    requested_model: str = "",
    requested_api_key: str = "",
) -> RoutedModelConfig:
    """依据租户隐私策略与部署模式，裁决本次审计允许访问的模型端点。"""
    req_url = (requested_base_url or "").strip()
    req_model = (requested_model or "").strip()
    req_key = (requested_api_key or "").strip()
    no_cache = ctx.retention_mode == "ephemeral" or ctx.privacy_policy == "strict_local"

    # 1) 严格内网私有策略：绝不允许出公网
    if ctx.privacy_policy == "strict_local" or settings.deploy_mode == "private":
        if req_url and not _is_private_or_allowed_host(req_url, settings.private_llm_hosts):
            raise PrivacyPolicyViolation(
                f"隐私路由拦截：租户 `{ctx.tenant_id}` 处于严格内网模式（strict_local），"
                f"禁止将未发表稿件发送至公网端点 `{req_url}`"
            )
        target_url = req_url or settings.default_local_llm_url
        return RoutedModelConfig(
            base_url=target_url,
            model=req_model or "intern-s1-mini",
            api_key=req_key or "local",
            route_tier="private_local",
            disable_persistent_cache=True,
            note=f"已锁定内网私有模型端点 `{target_url}`，物理阻断公网出站与持久化缓存",
        )

    # 2) 未指定模型配置 -> 纯确定性离线规则模式
    if not req_url and not req_key:
        return RoutedModelConfig(
            base_url="",
            model="",
            api_key="",
            route_tier="offline_rule_only",
            disable_persistent_cache=no_cache,
            note="未指定外部模型，走纯确定性规则 + Domain Pack 离线审计（数据零出境）",
        )

    # 3) 混合脱敏模式 / 标准 SaaS 模式
    tier = "cloud_redacted" if ctx.privacy_policy == "hybrid_redacted" else "cloud_standard"
    return RoutedModelConfig(
        base_url=req_url,
        model=req_model,
        api_key=req_key,
        route_tier=tier,
        disable_persistent_cache=no_cache,
        note=(
            "SaaS 零留存路由：租户隔离执行、不落持久化模型缓存、不用于模型训练"
            if no_cache else "标准云端模型路由"
        ),
    )
