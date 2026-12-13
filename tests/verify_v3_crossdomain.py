"""V3 跨学科科学容差、静态配置图、Domain Packs 与 L1-L3 自纠错闭环专项验收。

完全离线、零成本、确定性可复跑。
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paper2lab import aligner, mcp_server, readiness, selfcheck  # noqa: E402
from paper2lab.claim_agent import run_open_claim_audit  # noqa: E402
from paper2lab.config_graph import build_config_graph, safe_eval_expr  # noqa: E402
from paper2lab.domains import DOMAIN_REGISTRY  # noqa: E402
from paper2lab.domains.biomed_stats import check_grim  # noqa: E402
from paper2lab.models import (  # noqa: E402
    ClaimType, CodeInfo, Evidence, PaperInfo, Status, ToleranceVerdict,
)
from paper2lab.tabular_loader import load_tabular_results  # noqa: E402
from paper2lab.tolerance import (  # noqa: E402
    ToleranceRule, compare_quantities, compare_statistical_claim, compare_trends,
)
from paper2lab.units import convert_delta, convert_value, parse_quantity  # noqa: E402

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


def test_units_and_tolerance() -> None:
    print("\n=== 1. 物理量纲解析与四级科学容差内核 ===")
    # 仿射温度换算 vs 温度差换算
    k_val = convert_value(25.0, "°C", "K")
    check(k_val is not None and abs(k_val - 298.15) < 1e-6, "25 °C -> 298.15 K")
    dk = convert_delta(2.0, "°C", "K")
    check(dk is not None and abs(dk - 2.0) < 1e-6, "温差 ±2 °C -> ±2 K（不加 273.15）")

    q_temp = parse_quantity("25 ± 2 °C")
    check(q_temp is not None and abs(q_temp.si_value - 298.15) < 1e-6 and abs(q_temp.si_uncertainty - 2.0) < 1e-6,
          "parse_quantity('25 ± 2 °C') 正确解析 SI 值与温差")

    q_conc = parse_quantity("100 mM")
    check(q_conc is not None and abs(q_conc.si_value - 0.1) < 1e-9 and q_conc.si_unit == "mol/L",
          "parse_quantity('100 mM') -> 0.1 mol/L")

    # 保护：500K 不被误拆为开尔文
    q_steps = parse_quantity("500K")
    check(q_steps is not None and q_steps.value == 500000.0 and q_steps.dimension == "dimensionless",
          "无空格 500K 保持数量级 500000，不误判为开尔文")

    # 精确等价（跨单位）
    r_exact = compare_quantities("25 °C", "298.15 K")
    check(r_exact.verdict == ToleranceVerdict.EXACT_MATCH, "25 °C vs 298.15 K -> EXACT_MATCH")

    # 量纲冲突拦截
    r_dim = compare_quantities("25 °C", "25 min")
    check(r_dim.verdict == ToleranceVerdict.HARD_CONFLICT, "25 °C vs 25 min -> 量纲冲突 HARD_CONFLICT")

    # Tier 1: 论文自声明 ±SD 与区间与不等式
    r_sd = compare_quantities("82.4 ± 1.2%", "81.8%")
    check(r_sd.verdict == ToleranceVerdict.WITHIN_TOLERANCE and r_sd.tier == "tier1_paper_uncertainty",
          "Tier 1: 82.4 ± 1.2% vs 81.8% -> WITHIN_TOLERANCE")

    r_rng = compare_quantities("10–20 min", "900 s")
    check(r_rng.verdict == ToleranceVerdict.WITHIN_TOLERANCE, "Tier 1: 10–20 min vs 900 s (15 min) -> WITHIN_TOLERANCE")

    r_ineq = compare_quantities("p < 0.05", "0.012")
    check(r_ineq.verdict == ToleranceVerdict.WITHIN_TOLERANCE, "Tier 1: p < 0.05 vs 0.012 -> WITHIN_TOLERANCE")

    # Tier 2: Welch t 检验统计兼容 vs 显著冲突
    r_stat_ok = compare_statistical_claim(82.4, 0.8, 5, [81.8, 82.9, 82.1, 82.6, 82.0])
    check(r_stat_ok.verdict == ToleranceVerdict.STATISTICALLY_COMPATIBLE,
          "Tier 2: Welch t 检验样本分布兼容 -> STATISTICALLY_COMPATIBLE")
    r_stat_bad = compare_statistical_claim(82.4, 0.8, 5, [70.1, 71.2, 69.8, 70.5, 70.9])
    check(r_stat_bad.verdict == ToleranceVerdict.HARD_CONFLICT,
          "Tier 2: Welch t 检验显著偏离 -> HARD_CONFLICT")

    # Tier 4: 客观环境条件差异 -> CONDITIONAL_DEVIATION
    r_cond = compare_quantities(
        "90.0%", "84.0%",
        domain_rule=ToleranceRule(rel_tol=0.01, max_conditional_rel=0.15),
        conditions_paper={"hardware": "A100-FP32"},
        conditions_actual={"hardware": "RTX3060-FP16"},
    )
    check(r_cond.verdict == ToleranceVerdict.CONDITIONAL_DEVIATION,
          "Tier 4: 检测到客观硬件/精度差异 -> CONDITIONAL_DEVIATION（不判硬冲突）")

    # 趋势与单调性核验
    r_trend_ok = compare_trends([10, 20, 35, 50, 70], [4, 14, 29, 44, 64])
    check(r_trend_ok.verdict == ToleranceVerdict.DIRECTIONAL_TREND_MATCH,
          "趋势一致（绝对基线偏移但单调排序一致） -> DIRECTIONAL_TREND_MATCH")
    r_trend_bad = compare_trends([10, 20, 35, 50, 70], [70, 50, 35, 20, 10])
    check(r_trend_bad.verdict == ToleranceVerdict.HARD_CONFLICT,
          "趋势反转 -> HARD_CONFLICT")


def test_config_graph_and_tabular() -> None:
    print("\n=== 2. 静态配置图展开 + 安全符号求值 + 原始数据表零依赖解析 ===")
    # 恶意表达式必须被白名单 AST 拦截
    check(safe_eval_expr("__import__('os').system('echo hacked')", {}) is None,
          "safe_eval_expr 拦截任意函数调用")
    check(abs((safe_eval_expr("base_lr * batch_size / 256", {"base_lr": 1e-3, "batch_size": 64}) or 0) - 2.5e-4) < 1e-12,
          "safe_eval_expr 正确求值 lr 线性缩放公式")

    with tempfile.TemporaryDirectory() as tmp:
        zpath = Path(tmp) / "repo.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("configs/base.yaml", "base_lr: 0.001\nbatch_size: 64\nepochs: 100\n")
            zf.writestr("configs/exp.yaml", "defaults:\n  - base\nlearning_rate: ${base_lr}\nepochs: 200\n")
            zf.writestr("scripts/run.sh", "python train.py --seed 42 --dropout 0.2\n")
            zf.writestr("train.py", "base_lr = 0.001\nbatch_size = 64\nlearning_rate = base_lr * batch_size / 256\n")
        cg = build_config_graph(str(zpath))
        check(any("base.yaml -> configs/exp.yaml" in e for e in cg["inheritance"]),
              "Hydra defaults 继承链正确识别")
        check("seed" in cg["resolved"] and "dropout" in cg["resolved"],
              "Shell CLI 参数覆盖正确解析")
        check(any(abs(it["value"] - 2.5e-4) < 1e-9 for it in cg["expr_evaluated"]),
              "Python 动态算术表达式静态符号求值成功")

        # CSV 解析
        csv_path = Path(tmp) / "results.csv"
        csv_path.write_text("run,accuracy,yield\n1,81.8,76.0\n2,82.4,77.5\n3,82.1,76.8\n", encoding="utf-8")
        tab_csv = load_tabular_results(str(csv_path))
        check(tab_csv["row_count"] == 3 and abs(tab_csv["columns"]["accuracy"]["mean"] - 82.1) < 1e-6,
              "CSV 多轮实验数据表统计复算正确")

        # 最小合法 OpenXML XLSX 解析（零 openpyxl 依赖）
        xlsx_path = Path(tmp) / "results.xlsx"
        with zipfile.ZipFile(xlsx_path, "w") as xf:
            xf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<si><t>accuracy</t></si><si><t>loss</t></si></sst>',
            )
            xf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2"><v>91.2</v></c><c r="B2"><v>0.31</v></c></row>'
                '<row r="3"><c r="A3"><v>91.8</v></c><c r="B3"><v>0.29</v></c></row>'
                '</sheetData></worksheet>',
            )
        tab_xlsx = load_tabular_results(str(xlsx_path))
        check(tab_xlsx["row_count"] == 2 and abs(tab_xlsx["columns"]["accuracy"]["mean"] - 91.5) < 1e-6,
              "纯标准库 OpenXML .xlsx 解析正确")


def test_domain_packs() -> None:
    print("\n=== 3. 三大可插拔 Domain Pack 探测与确定性校验 ===")
    # 3a) BiomedStats: StatCheck + GRIM
    bio_text = (
        "In this randomized clinical trial of patients, the intervention group showed significant improvement "
        "(t(28) = 2.45, p = 0.021). However, secondary endpoint reported t(28) = 1.10, p = 0.01. "
        "The Likert score mean = 3.45 (n = 10) was impossible while score mean = 3.40 (n = 10) is valid."
    )
    packs, scores = DOMAIN_REGISTRY.detect(bio_text, [])
    check("biomed_stats" in [p.id for p in packs], f"自动识别 biomed_stats 学科包 (score={scores.get('biomed_stats')})")
    bio_paper = PaperInfo(page_count=1, page_texts=[(1, bio_text)])
    bio_checks = DOMAIN_REGISTRY.get("biomed_stats").run_checks(bio_paper)
    check(any("t(28)=2.45" in c["title"] and c["verdict"] == "exact_match" for c in bio_checks),
          "StatCheck: t(28)=2.45, p=0.021 独立复算通过")
    check(any("t(28)=1.1" in c["title"] and c["verdict"] == "hard_conflict" for c in bio_checks),
          "StatCheck: 检出 t(28)=1.10, p=0.01 显著性反转错报")
    ok_bad, _ = check_grim("3.45", 10)
    ok_good, _ = check_grim("3.40", 10)
    check((not ok_bad) and ok_good, "GRIM 检验正确区分 N=10 下 3.45(不可能) vs 3.40(合法)")

    # 3b) ChemMaterials: 产率 > 100% 与热力学绝对零度违背
    chem_text = (
        "The catalyst was synthesized in aqueous solvent (100 mM, pH 7.0) with molecular weight 180.16 g/mol "
        "for C6H12O6. The reaction yield was 112.5% when heated at -300 °C."
    )
    chem_paper = PaperInfo(page_count=1, page_texts=[(1, chem_text)])
    chem_checks = DOMAIN_REGISTRY.get("chem_materials").run_checks(chem_paper)
    check(any("产率" in c["title"] and c["verdict"] == "hard_conflict" for c in chem_checks),
          "ChemMaterials: 拦截产率 112.5% > 100% 物理上界违背")
    check(any("绝对零度" in c["title"] and c["verdict"] == "hard_conflict" for c in chem_checks),
          "ChemMaterials: 拦截 -300 °C < 0 K 热力学下界违背")

    # 3c) MLSimulation: FP16 下溢检查
    ml_paper = PaperInfo(
        page_count=1,
        page_texts=[(1, "We train our transformer with fp16 mixed precision and learning rate 1e-8.")],
        params={"learning_rate": Evidence("paper", "Page 1", "learning rate 1e-8", "1e-8", 1e-8)},
    )
    ml_checks = DOMAIN_REGISTRY.get("ml_simulation").run_checks(ml_paper)
    check(any(c["check_id"] == "ml_fp16_underflow" and c["verdict"] == "hard_conflict" for c in ml_checks),
          "MLSimulation: 检出 fp16 下 lr=1e-8 下溢落成 0 隐患")


def test_verifier_repair_and_readiness_mcp() -> None:
    print("\n=== 4. L1-L3 程序化验真 + 有界反例自纠错闭环 + 评分与 MCP ===")
    paper = PaperInfo(
        page_count=2,
        page_texts=[
            (1, "Reaction temperature was maintained at 25 ± 2 °C under nitrogen atmosphere. "
                "All samples were randomized before assay."),
            (2, "Measured yield reached 78.0 ± 2.5% across five independent replicates."),
        ],
        page_blocks={
            1: [{"text": "Reaction temperature was maintained at 25 ± 2 °C", "bbox": [0.1, 0.2, 0.8, 0.25]}],
        },
        results={
            "accuracy": Evidence("paper", "Page 2", "accuracy of 82.4 ± 1.2%", "82.4 ± 1.2%", 82.4),
        },
    )
    code = CodeInfo(file_lines={"train.py": 50})

    repair_calls = {"n": 0}

    def fake_ask(stage: str, prompt: str) -> dict:
        if stage == "extract":
            return {
                "claims": [
                    # ① 一次通过 L1-L3（单位换算 + Tier 1 误差带）
                    {
                        "subject": "reaction_temperature",
                        "domain": "chem_materials",
                        "claim_type": "measured_metric",
                        "statement": "反应温度 25 ± 2 °C",
                        "paper_evidence": {
                            "location": "Page 1",
                            "snippet": "Reaction temperature was maintained at 25 ± 2 °C",
                            "raw_value": "25 ± 2 °C",
                        },
                        "result_evidence": {
                            "location": "tabular",
                            "snippet": "temp = 299.15 K",
                            "raw_value": "299.15 K",
                        },
                    },
                    # ② 首次编造页码 Page 99 -> L1 拦截 -> 第 1 轮定向修复为 Page 2 后通过
                    {
                        "subject": "yield",
                        "domain": "chem_materials",
                        "claim_type": "measured_metric",
                        "statement": "实测产率 78.0 ± 2.5%",
                        "paper_evidence": {
                            "location": "Page 99",
                            "snippet": "Measured yield reached 78.0 ± 2.5%",
                            "raw_value": "78.0 ± 2.5%",
                        },
                        "result_evidence": {
                            "location": "tabular",
                            "snippet": "yield = 76.5%",
                            "raw_value": "76.5%",
                        },
                    },
                    # ③ 恶意死循环编造 -> 触发状态哈希熔断，绝不放行
                    {
                        "subject": "hallucinated_param",
                        "domain": "chem_materials",
                        "claim_type": "measured_metric",
                        "statement": "编造参数",
                        "paper_evidence": {
                            "location": "Page 1",
                            "snippet": "imaginary parameter 99999",
                            "raw_value": "99999",
                        },
                        "result_evidence": {
                            "location": "tabular",
                            "snippet": "99999",
                            "raw_value": "99999",
                        },
                    },
                    # ④ 高阶语义协议声明 -> L1 核实后显式隔离到 semantic_clues
                    {
                        "subject": "randomization_protocol",
                        "domain": "biomed_stats",
                        "claim_type": "semantic_claim",
                        "statement": "实验前所有样本均执行随机化分组",
                        "paper_evidence": {
                            "location": "Page 1",
                            "snippet": "All samples were randomized before assay.",
                            "raw_value": "",
                        },
                    },
                ]
            }
        repair_calls["n"] += 1
        if "Page 99" in prompt:
            return {
                "action": "update",
                "claim": {
                    "subject": "yield",
                    "domain": "chem_materials",
                    "claim_type": "measured_metric",
                    "statement": "实测产率 78.0 ± 2.5%",
                    "paper_evidence": {
                        "location": "Page 2",
                        "snippet": "Measured yield reached 78.0 ± 2.5%",
                        "raw_value": "78.0 ± 2.5%",
                    },
                    "result_evidence": {
                        "location": "tabular",
                        "snippet": "yield = 76.5%",
                        "raw_value": "76.5%",
                    },
                },
            }
        # 对编造项故意返回相同提案，测试状态哈希熔断防死循环
        return {
            "action": "update",
            "claim": {
                "subject": "hallucinated_param",
                "domain": "chem_materials",
                "claim_type": "measured_metric",
                "statement": "编造参数",
                "paper_evidence": {
                    "location": "Page 1",
                    "snippet": "imaginary parameter 99999",
                    "raw_value": "99999",
                },
                "result_evidence": {
                    "location": "tabular",
                    "snippet": "99999",
                    "raw_value": "99999",
                },
            },
        }

    bundle = run_open_claim_audit(
        paper, code=code,
        active_packs=DOMAIN_REGISTRY.all_packs(),
        ask_fn=fake_ask,
    )
    check(len(bundle.verified_claims) == 2, f"L1-L3 通过 2 条（一次通过+自纠错挽回），实际={len(bundle.verified_claims)}")
    check(bundle.stats["repaired"] == 1, f"定向自纠错挽回 1 条，实际={bundle.stats['repaired']}")
    check(bundle.stats["blocked_loop"] == 1 and len(bundle.unverified_claims) == 1,
          "恶意重复编造被状态哈希熔断，0 幻觉放行")
    check(len(bundle.semantic_clues) == 1 and bundle.semantic_clues[0].is_semantic_clue,
          "高阶语义声明显式隔离到 semantic_clues")
    temp_claim = next(c for c in bundle.verified_claims if c.subject == "reaction_temperature")
    check(temp_claim.verdict == ToleranceVerdict.WITHIN_TOLERANCE
          and temp_claim.paper_evidence.bbox == [0.1, 0.2, 0.8, 0.25],
          "温度换算+容差判定 WITHIN_TOLERANCE 且自动回填 PDF bbox 坐标")

    # 评分与自检兼容：合理误差带内结果 -> CONSISTENT、Risk.NONE、就绪度 100 且自检通过
    audit = aligner.align(paper, code, {"accuracy": 81.9})
    sc = selfcheck.run_selfcheck(audit)
    rd = readiness.compute_readiness(audit)
    acc_f = next(f for f in audit.findings if f.param_key == "result_accuracy")
    check(acc_f.status == Status.CONSISTENT
          and acc_f.tolerance_verdict == ToleranceVerdict.WITHIN_TOLERANCE
          and rd["categories"]["结果一致性"] == 100
          and sc["failed"] == 0,
          "合理误差带内实测结果不扣就绪度且通过 selfcheck 复算")

    # MCP 新增工具验证
    dp_res = mcp_server.tool_list_domain_packs()
    check(dp_res["ok"] and dp_res["count"] == 3, "MCP list_domain_packs 返回 3 个内置学科包")
    tc_res = mcp_server.tool_tolerance_compare("25 ± 2 °C", "299.15 K", domain="chem_materials")
    check(tc_res["ok"] and tc_res["verdict"] == "within_tolerance",
          "MCP tolerance_compare 跨单位容差比对返回 within_tolerance")


if __name__ == "__main__":
    test_units_and_tolerance()
    test_config_graph_and_tabular()
    test_domain_packs()
    test_verifier_repair_and_readiness_mcp()
    print(f"\n===== V3 专项验收汇总：通过 {PASSED}，失败 {FAILED} =====")
    raise SystemExit(1 if FAILED else 0)
