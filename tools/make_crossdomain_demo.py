"""生成 V3 跨学科受控演示包（生物医学统计 + 化学反应条件 + 多轮 CSV 实验数据表）。

用法：
    python tools/make_crossdomain_demo.py
产物落到 demo/crossdomain_paper.pdf 与 demo/crossdomain_results.csv（可直接拖入网页端演示）。
"""
from __future__ import annotations

from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"


def make_crossdomain_demo() -> tuple[Path, Path]:
    DEMO.mkdir(exist_ok=True)
    pdf_path = DEMO / "crossdomain_paper.pdf"
    csv_path = DEMO / "crossdomain_results.csv"

    doc = fitz.open()
    page1 = doc.new_page()
    page1.insert_text(
        (50, 60),
        (
            "Cross-Disciplinary Controlled Study: Catalytic Synthesis & Clinical Assay\n\n"
            "1. Synthesis Protocol\n"
            "Glucose (C6H12O6, MW = 180.16 g/mol, CAS 50-99-7) was dissolved in aqueous\n"
            "solvent at 100 mM concentration and maintained at 25 +/- 2 degC for 10-20 min.\n"
            "Catalytic reaction yield reached 78.0 +/- 2.5% across 5 independent replicates.\n\n"
            "2. Clinical Cohort Statistical Evaluation\n"
            "In this randomized clinical trial of patients, our method achieves an accuracy of 82.4%\n"
            "across biological replicates, showing significant improvement\n"
            "(t(28) = 2.45, p = 0.021). Secondary analysis reported t(28) = 1.10, p = 0.01.\n"
            "Likert rating score mean = 3.45 (n = 10) was recorded in Table 2.\n"
        ),
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()

    csv_path.write_text(
        "run,accuracy,yield\n"
        "1,81.8,76.8\n"
        "2,82.9,78.4\n"
        "3,82.1,77.5\n"
        "4,82.6,79.1\n"
        "5,82.0,78.2\n",
        encoding="utf-8",
    )
    return pdf_path, csv_path


if __name__ == "__main__":
    p, c = make_crossdomain_demo()
    print(f"Generated: {p} & {c}")
