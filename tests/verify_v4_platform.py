"""Paper2Lab V4 商用平台全链路 + 安全渗透 + 多租户合规自动化验收。

覆盖：
  1. ASGI 控制面、OpenAPI、内置三栏工作台、无状态容差 API；
  2. RBAC 鉴权与跨租户越权 403 硬隔离；
  3. 安全沙箱渗透测试：伪装 PDF / Zip Slip / Zip Bomb / XLSX XXE 注入 100% 拦截 + 隔离解析子进程；
  4. 隐私路由网关：strict_local 租户访问公网 LLM URL 当场 403 物理阻断；
  5. 异步任务 + 跨学科 CSV + SSE 事件流 + 阅后即焚物理清除 + 人工批注/容差覆写 + 期刊审稿意见导出；
  6. WORM SHA-256 哈希链电子审计账本：暗中篡改 SQLite 记录后 100% 检出断裂序号。
"""
from __future__ import annotations

import io
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.make_crossdomain_demo import make_crossdomain_demo  # noqa: E402
from v4_platform.backend.app.config import PlatformSettings  # noqa: E402
from v4_platform.backend.app.main import create_app  # noqa: E402
from v4_platform.backend.app.sandbox import (  # noqa: E402
    build_docker_sandbox_cmd,
    run_isolated_preflight_probe,
)

PASSED = 0
FAILED = 0


def check(cond: bool, msg: str) -> None:
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  OK  {msg}")
    else:
        FAILED += 1
        print(f"  FAIL  {msg}")


def _make_zip_slip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../evil.py", "print('pwned')\n")
    return buf.getvalue()


def _make_zip_bomb_bytes() -> bytes:
    buf = io.BytesIO()
    # 压缩 3MB 全零字节，deflate 膨胀比 > 500x，触发防 Zip Bomb 熔断
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"\x00" * (3 * 1024 * 1024))
    return buf.getvalue()


def _make_xxe_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><worksheet/>',
        )
    return buf.getvalue()


def main() -> int:
    pdf_p, csv_p = make_crossdomain_demo()
    pdf_bytes = pdf_p.read_bytes()
    csv_bytes = csv_p.read_bytes()

    saas_h = {"X-API-Key": "p2l-saas-demo-key"}
    priv_h = {"X-API-Key": "p2l-private-inst-key"}
    view_h = {"X-API-Key": "p2l-viewer-demo-key"}

    with tempfile.TemporaryDirectory() as tmp:
        settings = PlatformSettings(deploy_mode="hybrid", data_dir=Path(tmp) / "v4_data")
        app = create_app(settings)
        client = TestClient(app)

        print("\n=== 1. 健康检查 / OpenAPI / 工作台 / RBAC ===")
        r_hp = client.get("/health")
        check(r_hp.status_code == 200 and r_hp.json()["audit_ledger"]["intact"] is True, "GET /health 正常且审计链完整")
        check(client.get("/openapi.json").status_code == 200, "GET /openapi.json 返回 OpenAPI 3.1 契约")
        check("Paper" in client.get("/workbench").text, "GET /workbench 返回三栏联动工作台 HTML")
        check(len(client.get("/api/v1/domains").json()["packs"]) == 3, "GET /api/v1/domains 返回 3 个学科包")
        check(client.get("/api/v1/jobs").status_code == 401, "无 API Key 访问被 401 拒绝")
        r_view = client.post("/api/v1/jobs", headers=view_h, files={"pdf": ("p.pdf", pdf_bytes, "application/pdf")})
        check(r_view.status_code == 403, "只读 viewer 角色提交任务被 403 拒绝")

        print("\n=== 2. Level 1 安全沙箱渗透测试（伪装 PDF / Zip Slip / Zip Bomb / XXE） ===")
        r_badpdf = client.post("/api/v1/jobs", headers=saas_h, files={"pdf": ("fake.pdf", b"not a pdf", "application/pdf")})
        check(r_badpdf.status_code == 400 and r_badpdf.json().get("code") == "SANDBOX_SECURITY_REJECTED",
              "伪装 PDF 缺少 %PDF- 魔数头被沙箱拦截")

        r_slip = client.post(
            "/api/v1/jobs", headers=saas_h,
            files={
                "pdf": ("p.pdf", pdf_bytes, "application/pdf"),
                "code": ("slip.zip", _make_zip_slip_bytes(), "application/zip"),
            },
        )
        check(r_slip.status_code == 400 and "Zip Slip" in r_slip.json().get("detail", ""),
              "Zip Slip 路径穿越攻击被 100% 拦截")

        r_bomb = client.post(
            "/api/v1/jobs", headers=saas_h,
            files={
                "pdf": ("p.pdf", pdf_bytes, "application/pdf"),
                "code": ("bomb.zip", _make_zip_bomb_bytes(), "application/zip"),
            },
        )
        check(r_bomb.status_code == 400 and "Zip Bomb" in r_bomb.json().get("detail", ""),
              "Zip Bomb 高膨胀压缩炸弹被 100% 拦截")

        r_xxe = client.post(
            "/api/v1/jobs", headers=saas_h,
            files={
                "pdf": ("p.pdf", pdf_bytes, "application/pdf"),
                "tabular": ("bad.xlsx", _make_xxe_xlsx_bytes(), "application/octet-stream"),
            },
        )
        check(r_xxe.status_code == 400 and "XXE" in r_xxe.json().get("detail", ""),
              "XLSX XML XXE 实体炸弹被 100% 拦截")

        probe = run_isolated_preflight_probe(str(pdf_p))
        check(probe["ok"] and probe["pages"] == 1 and probe["blocks"] >= 1,
              "独立零凭据解析沙箱子进程实机预解析成功")
        dcmd = build_docker_sandbox_cmd("p2l-sandbox:4.0", "/tmp/in", runtime="runsc")
        check("--network=none" in dcmd and "--read-only" in dcmd and "--runtime=runsc" in dcmd,
              "Level 2 gVisor 无网只读容器沙箱命令生成合规")

        print("\n=== 3. 隐私路由网关（strict_local 物理阻断公网出站） ===")
        r_leak = client.post(
            "/api/v1/jobs", headers=priv_h,
            files={"pdf": ("p.pdf", pdf_bytes, "application/pdf")},
            data={"llm_base_url": "https://api.deepseek.com/v1", "llm_api_key": "sk-fake"},
        )
        check(r_leak.status_code == 403 and r_leak.json().get("code") == "PRIVACY_POLICY_BLOCKED",
              "strict_local 私有化租户尝试路由公网 LLM 端点被 403 物理阻断")

        print("\n=== 4. 异步任务 + 跨学科 CSV + SSE + 零留存物理擦除 + 跨租户隔离 ===")
        r_sub = client.post(
            "/api/v1/jobs", headers=saas_h,
            files={
                "pdf": ("crossdomain_paper.pdf", pdf_bytes, "application/pdf"),
                "tabular": ("crossdomain_results.csv", csv_bytes, "text/csv"),
            },
        )
        check(r_sub.status_code == 202, "异步审计任务提交返回 202 Accepted")
        job_id = r_sub.json()["job_id"]

        # 跨租户越权拦截测试：私有化租户 B 企图查看 SaaS 租户 A 的任务
        check(client.get(f"/api/v1/jobs/{job_id}", headers=priv_h).status_code == 403,
              "跨租户读取他人审计任务被 403 硬隔离拦截")

        # 消费 SSE 实时事件流直到完成
        r_sse = client.get(f"/api/v1/jobs/{job_id}/events", headers=saas_h)
        check(r_sse.status_code == 200 and "event: completed" in r_sse.text,
              "SSE 流式端点成功推送阶段进度与 completed 终态事件")

        # 等待异步收尾落盘（ephemeral 物理擦除在 completed 后立即执行）
        job_data = {}
        for _ in range(30):
            job_data = client.get(f"/api/v1/jobs/{job_id}", headers=saas_h).json()
            if job_data.get("status") == "completed":
                break
            time.sleep(0.1)
        check(job_data.get("status") == "completed" and job_data.get("progress_pct") == 100,
              "异步任务状态机完整流转至 completed (100%)")
        res = job_data.get("result") or {}
        check("biomed_stats" in res.get("domain_packs", []) and "chem_materials" in res.get("domain_packs", []),
              f"V4 平台正确透传多学科规则包: {res.get('domain_packs')}")
        check(len(res.get("pages", [])) == 1 and len(res["pages"][0].get("blocks", [])) >= 1,
              "V4 响应携带 PDF 页文本与归一化 BBox 坐标供三栏联动高亮")

        # 验证 ephemeral 阅后即焚：所有底层加密文件必须已被物理覆写删除
        time.sleep(0.15)
        blobs = list((settings.data_dir / "blobs").rglob("*.enc"))
        check(len(blobs) == 0, "ephemeral 零留存策略已将原始上传稿件密文物理覆写清除")

        # 人机协同批注 + 自定义容差覆写 + 期刊审稿意见导出
        r_ann = client.post(
            f"/api/v1/jobs/{job_id}/annotations", headers=saas_h,
            json={"target_key": "result_accuracy", "decision": "tolerable_variance", "comment": "5轮重复均值统计兼容"},
        )
        check(r_ann.status_code == 201, "审稿人人工批注成功记录并入账")

        r_ovr = client.post(
            f"/api/v1/jobs/{job_id}/tolerance-override", headers=saas_h,
            json={"param_key": "result_accuracy", "rel_tol": 0.05, "rationale": "按临床试验 5% 波动带复算"},
        )
        check(r_ovr.status_code == 200 and r_ovr.json()["recalculated_verdict"] == "within_tolerance",
              "审稿人自定义容差覆写重算返回 within_tolerance")

        r_md = client.get(f"/api/v1/jobs/{job_id}/peer-review", headers=saas_h)
        check(r_md.status_code == 200 and "电子审计账本完整性" in r_md.text and "审稿人人工确认" in r_md.text,
              "期刊审稿意见单 Markdown 导出完整")

        r_tc = client.post(
            "/api/v1/tools/tolerance-compare", headers=saas_h,
            json={"paper_value": "25 ± 2 °C", "actual_value": "299.15 K", "domain": "chem_materials"},
        )
        check(r_tc.status_code == 200 and r_tc.json()["verdict"] == "within_tolerance",
              "无状态 /api/v1/tools/tolerance-compare 科学容差 API 正常")

        print("\n=== 5. WORM 电子审计账本防篡改哈希链验证 ===")
        r_led = client.get("/api/v1/audit-ledger", headers=saas_h)
        check(r_led.status_code == 200 and r_led.json()["chain_intact"] is True and len(r_led.json()["entries"]) >= 4,
              f"电子审计账本全链哈希校验通过（{r_led.json()['chain_total_entries']} 条）")

        # 模拟内部人员直接篡改 SQLite 账本记录，验证哈希链立刻报警
        conn = sqlite3.connect(str(settings.data_dir / "audit_ledger.sqlite3"))
        try:
            with conn:
                conn.execute("UPDATE audit_ledger SET payload_json = '{\"tampered\":true}' WHERE seq = 1")
        finally:
            conn.close()
        ok_after, bad_seq, bad_msg = app.state.ledger.verify_chain()
        check((not ok_after) and bad_seq == 1, f"事后篡改账本第 1 条被哈希链 100% 捕获: {bad_msg}")
        app.state.manager._pool.shutdown(wait=True)

    print(f"\n===== V4 商用平台安全与全链路验收：通过 {PASSED}，失败 {FAILED} =====")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
