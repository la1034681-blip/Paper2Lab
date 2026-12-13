"""V4 商用平台全局配置中心（同构支持 SaaS 云端版与内网私有化版）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PLATFORM_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLATFORM_ROOT.parent.parent


@dataclass
class PlatformSettings:
    deploy_mode: str = os.environ.get("P2L_DEPLOY_MODE", "hybrid")  # saas | private | hybrid
    data_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("P2L_V4_DATA_DIR", str(PLATFORM_ROOT / "runtime_data"))
    ))
    kms_master_secret: str = os.environ.get(
        "P2L_KMS_MASTER_SECRET", "paper2lab-v4-dev-master-key-change-in-prod"
    )
    # 私有化允许的模型服务白名单主机（strict_local 租户强制只允许路由至这些端点）
    private_llm_hosts: tuple[str, ...] = (
        "127.0.0.1", "localhost", "::1", "vllm-internal", "intern-s1-local", "ollama",
    )
    default_local_llm_url: str = os.environ.get(
        "P2L_LOCAL_LLM_URL", "http://127.0.0.1:8080/v1"
    )
    # 沙箱安全硬限
    max_upload_bytes: int = 50 * 1024 * 1024        # 单文件上传 50MB
    max_zip_uncompressed_bytes: int = 200 * 1024 * 1024  # 解压总上限 200MB
    max_zip_ratio: float = 100.0                    # 防 Zip Bomb 膨胀比硬上限
    max_zip_files: int = 5000
    sandbox_timeout_seconds: int = 120
    # 默认留存时间（秒）
    ephemeral_ttl_seconds: int = 900                # 阅后即焚（15 分钟保底清扫 + 完成后可立即手动销毁）
    short_term_ttl_seconds: int = 86400             # 短期审阅（24 小时）
    max_workers: int = int(os.environ.get("P2L_V4_WORKERS", "4"))

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "blobs").mkdir(parents=True, exist_ok=True)
