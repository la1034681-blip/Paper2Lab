"""V3 驾驶舱 UI 与跨学科无代码+CSV 端到端验收。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paper2lab.pipeline import run_audit  # noqa: E402
from paper2lab.v3ui import tolerance_gauge_html, v3_overview_html, verdict_badge_html  # noqa: E402
from tools.make_crossdomain_demo import make_crossdomain_demo  # noqa: E402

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


def main() -> int:
    pdf_p, csv_p = make_crossdomain_demo()
    check(pdf_p.exists() and csv_p.exists(), "跨学科受控演示包生成成功")

    # 1) 无代码 + CSV 原始数据表全流程端到端（单路径 + 多智能体图双路径都必须保留 V3 产物）
    audit, rpt = run_audit(str(pdf_p), "", None, tabular_path=str(csv_p), force_mock=True)
    check("chem_materials" in audit.domain_packs and "biomed_stats" in audit.domain_packs,
          f"跨学科复合论文同时激活 chem_materials + biomed_stats: {audit.domain_packs}")
    from paper2lab.graph import run_audit_multagent as _ram_v3
    audit_mg, _ = _ram_v3(str(pdf_p), "", None, tabular_path=str(csv_p), force_mock=True)
    check("chem_materials" in audit_mg.domain_packs and "biomed_stats" in audit_mg.domain_packs
          and len(audit_mg.domain_checks) == len(audit.domain_checks)
          and audit_mg.tabular_summary.get("row_count") == 5,
          f"多智能体图模式完整保留 V3 学科包({audit_mg.domain_packs})、确定性校验({len(audit_mg.domain_checks)})与数据表统计")
    check(audit.tabular_summary.get("row_count") == 5, "CSV 5 轮重复实验成功统计载入")
    check(any("t(28)=1.1" in c["title"] and c["verdict"] == "hard_conflict" for c in audit.domain_checks),
          "端到端自动检出生物医学统计 p 值显著性反转错报")
    check(any("GRIM" in c["title"] and c["verdict"] == "hard_conflict" for c in audit.domain_checks),
          "端到端自动检出 GRIM 数学不可能均值")
    check(audit.readiness["categories"]["结果一致性"] == 100,
          "5 轮 CSV 实测均值与论文 82.4% 统计兼容，结果一致性满分 100 不误扣分")

    # 2) V3 UI 组件渲染校验
    html = v3_overview_html(audit)
    check("跨学科规则包与多源底座" in html and "生物医学与统计实验" in html and "化学与材料科学" in html,
          "v3_overview_html 正确渲染多学科规则包徽章")
    check("学科规则包确定性校验" in html and "GRIM" in html,
          "v3_overview_html 正确渲染学科确定性校验表")
    check("原始实验数据表" in html and "95% CI" in html,
          "v3_overview_html 正确渲染原始数据表统计摘要")
    gauge = tolerance_gauge_html("Yield", 78.0, 77.2, low=75.5, high=80.5, verdict="within_tolerance", unit="%")
    check("v3-track" in gauge and "v3-band" in gauge and "合理误差内一致" in gauge,
          "tolerance_gauge_html 正确渲染容差标尺与徽章")
    check("条件性偏移" in verdict_badge_html("conditional_deviation"),
          "verdict_badge_html 正确渲染条件性偏移徽章")

    # 3) app.py 语法校验与既有 UI 守卫零破坏
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    compile(app_src, "app.py", "exec")
    check(True, "app.py 编译语法无误")
    check('"csv"' in app_src and '"xlsx"' in app_src and 'v3_overview_html' in app_src,
          "app.py 已接入 CSV/XLSX 上传与 V3 视图")

    res = subprocess.run([sys.executable, str(ROOT / "tests" / "verify_switches_removed.py")],
                         capture_output=True, text=True)
    check(res.returncode == 0, "既有 UI 守卫 verify_switches_removed.py 全通过")

    res2 = subprocess.run([sys.executable, str(ROOT / "tests" / "verify_graph_flags.py")],
                          capture_output=True, text=True)
    check(res2.returncode == 0, "既有图透传守卫 verify_graph_flags.py 全通过")

    # 4) 自动拉取模型列表 + 极速本地探测 + 统一驾驶舱商用安全合规模块验证
    import http.server
    import json
    import tempfile
    import threading
    import time
    from paper2lab.llm import list_available_models, probe_local
    from paper2lab.commercial_ui import (
        append_ledger, preflight_sandbox_check, secure_purge_files, verify_ledger,
    )

    t0 = time.monotonic()
    pr = probe_local(port=59996, timeout=0.9)
    el = time.monotonic() - t0
    check((not pr["ok"]) and el < 0.35, f"probe_local 空闲端口极速返回 ({el * 1000:.0f}ms < 350ms)")

    class _MockModels(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer sk-good":
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/v1/models":
                body = json.dumps({"data": [{"id": "deepseek-chat"}, {"id": "qwen-vl-max"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()
        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockModels)
    mp = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        m_ok = list_available_models("sk-good", f"http://127.0.0.1:{mp}")
        check(m_ok["ok"] and m_ok["models"] == ["deepseek-chat", "qwen-vl-max"],
              "list_available_models 自动补全 /v1/models 并拉取可选模型列表")
        m_anth = list_available_models("sk-good", f"http://127.0.0.1:{mp}/anthropic")
        check(m_anth["ok"] and m_anth["models"] == ["deepseek-chat", "qwen-vl-max"],
              "list_available_models 自动兼容 /anthropic 路径并拉取模型列表")
        m_401 = list_available_models("sk-bad", f"http://127.0.0.1:{mp}/v1")
        check((not m_401["ok"]) and "401" in m_401["error"],
              "list_available_models 认证失败平滑返回友好错误")
    finally:
        srv.shutdown()
        srv.server_close()

    from paper2lab import qa as _qa
    body_ov, _ = _qa.answer(audit, "总结一下这篇论文的审计结果和主要问题", [], api_key="")
    check("本轮审计总览" in body_ov or "审计事实" in body_ov,
          "问一问对泛化总览提问在离线/降级态返回真实审计摘要")
    deck_src = (ROOT / "paper2lab" / "deckui.py").read_text(encoding="utf-8")
    check("on_dismiss=_clear_focus" in deck_src and 'if st.button("收起详情"' in deck_src and "st.rerun()" in deck_src,
          "deckui 详情弹窗收起按钮与关闭回调可立即关闭弹窗")

    # 长论文实验页优先采样 + 结构化表格预览测试
    from paper2lab.claim_agent import _build_paper_excerpt
    from paper2lab.models import PaperInfo as _PI
    long_pages = [(1, "Title: Long Paper. Abstract: We study methods.")] + [
        (i, f"Background filler paragraph {i} " * 40) for i in range(2, 15)
    ] + [
        (15, "4. Experiments and Results. Table 1 shows accuracy 92.4 ± 0.5% with temperature 80 °C, p < 0.01, yield 88%."),
        (16, "References\n[1] Doe et al. 2020. " * 30),
    ]
    long_paper = _PI(
        title="Long Paper",
        page_count=16,
        page_texts=long_pages,
        tables=[{"page": 15, "index": 1, "rows": [["Method", "Accuracy", "Yield"], ["Ours", "92.4 ± 0.5%", "88%"]]}],
    )
    ex = _build_paper_excerpt(long_paper, max_chars=4000)
    check("[Page 15]" in ex and "结构化论文表格摘录" in ex and "92.4 ± 0.5%" in ex,
          "长论文智能采样优先命中第 15 页实验结果与结构化表格（不再只截前 3 页）")

    # 沙箱防 Zip Bomb 仍 100% 拦截
    import zipfile as _zf
    with tempfile.TemporaryDirectory() as td_b:
        bomb_p = Path(td_b) / "bomb.zip"
        with _zf.ZipFile(bomb_p, "w", compression=_zf.ZIP_DEFLATED) as z:
            z.writestr("zeros.txt", b"\x00" * (3 * 1024 * 1024))
        blocked = False
        try:
            preflight_sandbox_check(b"%PDF-1.4 ok", str(bomb_p))
        except ValueError as ve:
            blocked = "Zip Bomb" in str(ve) or "100x" in str(ve)
        check(blocked, "升级流式白名单后，高膨胀比 Zip Bomb 仍被 100% 拦截")

    led: list[dict] = []
    append_ledger(led, "AUDIT_COMPLETED", {"fp": "demo"})
    append_ledger(led, "REVIEWER_ANNOTATION", {"param": "lr"})
    check(verify_ledger(led)[0], "统一驾驶舱 WORM SHA-256 防篡改账本正常通过")
    led[0]["payload_json"] = '{"tampered":true}'
    check(not verify_ledger(led)[0], "统一驾驶舱账本事后篡改 100% 检出")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "secret.pdf"
        fp.write_bytes(b"%PDF-1.4 payload")
        check(preflight_sandbox_check(fp.read_bytes())["ok"], "统一驾驶舱 Level 1 安全沙箱体检通过")
        check(secure_purge_files([str(fp)]) == 1 and not fp.exists(), "统一驾驶舱阅后即焚物理清除成功")
    check("p2l_model_select" in app_src and "render_commercial_review_panel" in app_src,
          "app.py 已融合模型自动下拉选择与商用协同审阅面板")

    print(f"\n===== V3 UI 与跨学科端到端验收：通过 {PASSED}，失败 {FAILED} =====")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
