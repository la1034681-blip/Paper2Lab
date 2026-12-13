"""V4 分级安全沙箱隔离器（Level 1 不可信文件解析沙箱 + Level 2 受控 Dry-Run 沙箱规范）。

防线覆盖：
  1. Zip Slip 防护：拦截任何含 `..`、绝对路径、驱动器盘符或反斜杠穿越的归档成员；
  2. Zip Bomb 防护：硬限制总解压体积、压缩膨胀比（默认 ≤ 100x）与最大文件数；
  3. 畸形 PDF 与 XML/XXE 防护：校验 `%PDF-` 魔数头；拒绝 XLSX/XML 中的 `<!DOCTYPE` / `<!ENTITY` 实体炸弹；
  4. 进程/容器隔离：支持无网只读 Docker / gVisor (`runsc`) 容器规格生成，并内置零敏感环境变量、
     硬超时强杀的受限子进程沙箱执行器（开箱可实机测试）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .config import PlatformSettings, REPO_ROOT


class SandboxSecurityError(ValueError):
    """上传文件或沙箱执行触发安全红线（Zip Bomb / Zip Slip / XXE / 越界）。"""


@dataclass(frozen=True)
class SafetyReport:
    ok: bool
    kind: str
    checks_passed: list[str]
    metrics: dict[str, Any]


def inspect_pdf_safety(data: bytes, settings: PlatformSettings) -> SafetyReport:
    if not data:
        raise SandboxSecurityError("PDF 文件为空")
    if len(data) > settings.max_upload_bytes:
        raise SandboxSecurityError(f"PDF 超过大小上限（{settings.max_upload_bytes} bytes）")
    # 校验前 1024 字节内包含 %PDF- 文件头
    if b"%PDF-" not in data[:1024]:
        raise SandboxSecurityError("非法 PDF 文件：缺少 %PDF- 文件头魔数（疑似伪装文件）")
    return SafetyReport(
        ok=True, kind="pdf",
        checks_passed=["non_empty", "size_limit", "pdf_magic_header"],
        metrics={"size_bytes": len(data)},
    )


def inspect_zip_safety(zip_path: str | Path, settings: PlatformSettings) -> SafetyReport:
    """Level 1 压缩包安全前置闸门：防 Zip Slip + Zip Bomb + 异常成员数量。"""
    p = Path(zip_path)
    if not p.exists():
        raise SandboxSecurityError("代码压缩包不存在")
    if p.stat().st_size > settings.max_upload_bytes:
        raise SandboxSecurityError("代码压缩包超过上传体积上限")

    total_uncompressed = 0
    total_compressed = 0
    file_count = 0
    try:
        with zipfile.ZipFile(p, "r") as zf:
            for info in zf.infolist():
                name = info.filename or ""
                norm = name.replace("\\", "/")
                # 1) 防 Zip Slip（路径穿越 / 绝对路径 / Windows 盘符）
                if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in norm.split("/"):
                    raise SandboxSecurityError(f"检测到 Zip Slip 路径穿越攻击成员: `{name}`")
                if info.is_dir():
                    continue
                file_count += 1
                if file_count > settings.max_zip_files:
                    raise SandboxSecurityError(f"压缩包文件数超过安全上限（>{settings.max_zip_files}）")
                total_uncompressed += int(info.file_size or 0)
                total_compressed += max(1, int(info.compress_size or 0))
                if total_uncompressed > settings.max_zip_uncompressed_bytes:
                    raise SandboxSecurityError(
                        f"检测到疑似 Zip Bomb：解压总体积 {total_uncompressed} bytes "
                        f"超过安全上限 {settings.max_zip_uncompressed_bytes} bytes"
                    )
                if info.file_size >= 1024 * 1024:
                    ratio = info.file_size / max(1, info.compress_size)
                    if ratio > settings.max_zip_ratio:
                        raise SandboxSecurityError(
                            f"检测到疑似 Zip Bomb：成员 `{name}` 压缩膨胀比 {ratio:.1f}x "
                            f"超过安全上限 {settings.max_zip_ratio:.0f}x"
                        )
    except zipfile.BadZipFile as exc:
        raise SandboxSecurityError(f"损坏或非法的 ZIP 归档: {exc}") from exc

    overall_ratio = total_uncompressed / max(1, total_compressed)
    if total_uncompressed >= 1024 * 1024 and overall_ratio > settings.max_zip_ratio:
        raise SandboxSecurityError(
            f"检测到疑似 Zip Bomb：整体膨胀比 {overall_ratio:.1f}x 超限"
        )
    return SafetyReport(
        ok=True, kind="zip",
        checks_passed=["zip_slip_free", "zip_bomb_free", "file_count_limit"],
        metrics={
            "files": file_count,
            "uncompressed_bytes": total_uncompressed,
            "compression_ratio": round(overall_ratio, 2),
        },
    )


def inspect_tabular_safety(path: str | Path, settings: PlatformSettings) -> SafetyReport:
    """Level 1 数据表安全闸门：校验大小、防 XLSX Zip Slip/Bomb 与 XML XXE 注入。"""
    p = Path(path)
    if not p.exists():
        raise SandboxSecurityError("实验数据文件不存在")
    sz = p.stat().st_size
    if sz > settings.max_upload_bytes:
        raise SandboxSecurityError("实验数据文件超过大小上限")
    ext = p.suffix.lower()
    if ext == ".xlsx":
        inspect_zip_safety(p, settings)
        with zipfile.ZipFile(p, "r") as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith(".xml") and info.file_size < 5 * 1024 * 1024:
                    head = zf.read(info)[:4096]
                    if b"<!ENTITY" in head.upper() or b"<!DOCTYPE" in head.upper():
                        raise SandboxSecurityError(f"检测到 XLSX XML XXE/实体炸弹注入: `{info.filename}`")
    return SafetyReport(
        ok=True, kind=ext.lstrip(".") or "tabular",
        checks_passed=["size_limit", "xxe_free"],
        metrics={"size_bytes": sz},
    )


def build_docker_sandbox_cmd(
    image: str,
    input_dir: str,
    *,
    runtime: str = "",          # 生产环境设为 "runsc" (gVisor)
    memory_limit: str = "512m",
    cpus: str = "1.0",
) -> list[str]:
    """生成无网、只读、去特权、限 PIDs/内存的商用级容器沙箱命令（Level 1 / Level 2 通用）。"""
    cmd = [
        "docker", "run", "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--pids-limit=64",
        f"--memory={memory_limit}",
        f"--cpus={cpus}",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=64m",
        "-v", f"{input_dir}:/work/input:ro",
    ]
    if runtime:
        cmd.insert(2, f"--runtime={runtime}")
    cmd.append(image)
    return cmd


def run_isolated_preflight_probe(
    pdf_path: str,
    code_path: str = "",
    *,
    timeout: int = 30,
) -> dict:
    """在清空敏感环境变量的独立子进程中执行不可信文件预解析探测（隔离 PyMuPDF C 扩展崩溃风险）。"""
    script = (
        "import json, sys; "
        f"sys.path.insert(0, {str(REPO_ROOT)!r}); "
        "from paper2lab.paper_parser import parse_paper; "
        "p = parse_paper(sys.argv[1]); "
        "print(json.dumps({'ok': True, 'pages': p.page_count, 'title': p.title[:120], 'blocks': len(p.page_blocks)}, ensure_ascii=False))"
    )
    # 剥离所有宿主机 API Key / 云凭证环境变量，只保留最小运行环境
    safe_env = {
        k: v for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "PYTHONIOENCODING"}
    }
    safe_env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-c", script, pdf_path],
        env=safe_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise SandboxSecurityError(f"隔离解析沙箱异常退出 (code={proc.returncode}): {proc.stderr[-200:]}")
    # 取最后一行 JSON（绕过 fitz C 层 stdout 提示）
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise SandboxSecurityError("隔离解析沙箱未返回合法结构化输出")
    return json.loads(lines[-1])
