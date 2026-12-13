"""学科规则包 3：生物医学与统计实验（biomed_stats）。

职责（突破“必须有代码才可审”的局限，支持湿实验/临床统计论文 + 可选原始数据表）：
  1. StatCheck 风格统计量复算：抽取论文中的 `t(df)=..., p=...`、`F(df1, df2)=..., p=...`、
     `χ²(df)=..., p=...`，独立重算精确 p 值并核对是否与声明矛盾或跨过 0.05 显著性决策边界；
  2. GRIM 均值粒度合法性检验：核验整数样本量 N 下，报告的离散量表/整数均值小数是否数学可行；
  3. 原始数据表（CSV/Excel）与论文报告均值/SD/样本量 N 的统计兼容核验。
"""
from __future__ import annotations

import math
import re
from typing import Optional

from ..models import ClaimType, CodeInfo, PaperInfo, ToleranceVerdict
from ..tolerance import (
    ToleranceRule,
    chi2_upper_p,
    f_test_upper_p,
    student_t_two_tailed_p,
)
from .base import DomainPack

_BIO_HINT = re.compile(
    r"(?i)\b(patients?|cohort|clinical\s+trial|randomized|placebo|p\s*[<≤=]\s*0?\.\d+|"
    r"95%\s*CI|odds\s+ratio|hazard\s+ratio|ANOVA|Mann[\s\-]Whitney|Wilcoxon|"
    r"biological\s+replicates?|in\s+vitro|in\s+vivo|cell\s+line|expression|"
    r"mice|rat|assay|ELISA|PCR|qPCR|RNA[\s\-]seq)\b|"
    r"患者|队列|随机对照|临床试验|显著性|对照组|实验组|生物重复|体外|体内|方差分析"
)

# StatCheck 常用统计报告正则（兼容括号 `F(2,45)` 与 PDF 下标展开 `F2,45`/`t28`、Unicode 负号 `−`/`–` 及科学计数法 p 值）
_PVAL_NUM = r"(?:0?\.\d+(?:[eE][+-]?\d+)?|\d+(?:\.\d+)?[eE][+-]?\d+)"
_T_STAT_RE = re.compile(
    r"(?i)\bt\s*(?:\(\s*(\d+(?:\.\d+)?)\s*\)|(\d+(?:\.\d+)?))\s*=\s*([+-−–]?\d+(?:\.\d+)?)\s*[,;]\s*"
    rf"p\s*(=|<|<=|≤|>|>=|≥)\s*({_PVAL_NUM})"
)
_F_STAT_RE = re.compile(
    r"(?i)\bF\s*(?:\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)|(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?))\s*=\s*(\d+(?:\.\d+)?)\s*[,;]\s*"
    rf"p\s*(=|<|<=|≤|>|>=|≥)\s*({_PVAL_NUM})"
)
_CHI2_STAT_RE = re.compile(
    r"(?i)(?:χ\s*[²2]|chi\s*2|x\s*[²2])\s*\(\s*(?:df\s*=\s*)?(\d+(?:\.\d+)?)\s*(?:,\s*N\s*=\s*\d+\s*)?\)\s*=\s*"
    rf"(\d+(?:\.\d+)?)\s*[,;]\s*p\s*(=|<|<=|≤|>|>=|≥)\s*({_PVAL_NUM})"
)
_R_STAT_RE = re.compile(
    r"(?i)\br\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*=\s*([+-−–]?0?\.\d+)\s*[,;]\s*"
    rf"p\s*(=|<|<=|≤|>|>=|≥)\s*({_PVAL_NUM})"
)
# 仅匹配真正裸写的 p > 1（严格排除科学计数法如 p = 5.5e-6 / 5.5 × 10^-6 及 PDF 上标断字如 1.4-8）
_BAD_PVAL_RE = re.compile(
    r"(?i)\bp\s*=\s*([1-9]\d*\.\d+)(?!\s*(?:[eE]\s*[+-−–]?\d|[×x\*·]\s*10|[-−–]\d|\d))"
)


def _fnum(s: str) -> float:
    return float((s or "").replace("−", "-").replace("–", "-"))

# GRIM 候选：明确写出整数量表/计分 + 样本量 N + 小数均值（如 "score mean = 3.45 (n = 10)"）
_GRIM_RE = re.compile(
    r"(?i)\b(?:score|rating|likert|count|items?)\b[^.;。\n]{0,40}?"
    r"\b(?:mean|M)\s*(?:=|is|was)?\s*(\d+\.\d{1,2})\b[^.;。\n]{0,30}?"
    r"\(\s*[nN]\s*=\s*(\d{1,2})\s*\)"
)


def check_grim(mean_str: str, n: int) -> tuple[bool, str]:
    """GRIM 检验（Brown & Heathers 2017）：检查整数样本量 n 下报告均值是否数学上可能存在。"""
    if n <= 0 or n > 100 or "." not in mean_str:
        return True, "样本量或小数位超出 GRIM 适用范围（跳过）"
    decimals = len(mean_str.split(".")[1])
    if decimals > 2:
        return True, "超过两位小数，跳过 GRIM 检验"
    target = float(mean_str)
    # 检验是否存在整数总和 k 使得 k/n 在标准四舍五入（或银行家舍入）下等于 target
    half_ulp = 0.5 * (10.0 ** (-decimals))
    lo_k = int((target - half_ulp) * n) - 1
    hi_k = int((target + half_ulp) * n) + 2
    for k in range(max(0, lo_k), max(0, hi_k) + 1):
        val = k / n
        if abs(val - target) <= half_ulp + 1e-9:
            return True, f"存在合法整数总和 k={k}（{k}/{n} = {val:.4f} ≈ {mean_str}）"
    return False, (
        f"GRIM 检验不通过：当 N={n} 时，不存在任何整数总和除以 {n} 四舍五入后等于 {mean_str}"
    )


def _compare_p_value(computed_p: float, op: str, reported_p: float, raw_p_str: str) -> tuple[str, str]:
    """比对重算 p 值与论文报告 p 值，特别标注是否跨过 α=0.05 决策边界。"""
    decimals = len(raw_p_str.split(".")[1]) if "." in raw_p_str else 2
    round_tol = 0.5 * (10.0 ** (-decimals)) + 1e-4
    op_norm = op.replace("≤", "<=").replace("≥", ">=")

    if op_norm == "=":
        if abs(computed_p - reported_p) <= round_tol:
            return ToleranceVerdict.EXACT_MATCH.value, (
                f"重算 p={computed_p:.4f} 与论文报告 p={raw_p_str} 在舍入精度内完全一致"
            )
        # 是否跨过 0.05 显著性边界（决策错误）
        decision_flip = (computed_p < 0.05) != (reported_p < 0.05)
        if decision_flip:
            return ToleranceVerdict.HARD_CONFLICT.value, (
                f"严重统计报告冲突：重算 p={computed_p:.4f}，论文报告 p={raw_p_str}，显著性结论（α=0.05）反转"
            )
        if abs(computed_p - reported_p) <= 0.01:
            return ToleranceVerdict.WITHIN_TOLERANCE.value, (
                f"重算 p={computed_p:.4f} 与报告 p={raw_p_str} 存在轻微数值差异（未影响显著性结论）"
            )
        return ToleranceVerdict.HARD_CONFLICT.value, (
            f"统计报告不一致：重算 p={computed_p:.4f} 与报告 p={raw_p_str} 偏差显著"
        )

    # 不等式报告：p < 0.05 / p > 0.05
    if op_norm in ("<", "<="):
        if computed_p <= reported_p + round_tol:
            return ToleranceVerdict.WITHIN_TOLERANCE.value, (
                f"重算 p={computed_p:.4g} 满足论文声明 p {op_norm} {raw_p_str}"
            )
        return ToleranceVerdict.HARD_CONFLICT.value, (
            f"统计报告冲突：重算 p={computed_p:.4g} 不满足论文声明 p {op_norm} {raw_p_str}"
        )
    if op_norm in (">", ">="):
        if computed_p >= reported_p - round_tol:
            return ToleranceVerdict.WITHIN_TOLERANCE.value, (
                f"重算 p={computed_p:.4g} 满足论文声明 p {op_norm} {raw_p_str}"
            )
        return ToleranceVerdict.HARD_CONFLICT.value, (
            f"统计报告冲突：重算 p={computed_p:.4g} 不满足论文声明 p {op_norm} {raw_p_str}"
        )
    return ToleranceVerdict.INDETERMINATE.value, f"无法解析比较符 {op}"


class BiomedStatsPack(DomainPack):
    id = "biomed_stats"
    name = "生物医学与统计实验"
    description = "覆盖无代码/湿实验/临床统计论文的 p 值独立复算（StatCheck）、GRIM 均值合法性检验与生物重复统计兼容核验"

    def detect_score(self, paper_text: str, code_files: list[str]) -> float:
        text = paper_text or ""
        hits = len(_BIO_HINT.findall(text))
        stat_hits = (
            len(_T_STAT_RE.findall(text))
            + len(_F_STAT_RE.findall(text))
            + len(_CHI2_STAT_RE.findall(text))
            + len(_R_STAT_RE.findall(text))
        )
        r_bonus = 0.15 if any(f.lower().endswith((".r", ".rmd", ".sas", ".csv", ".xlsx")) for f in (code_files or [])) else 0.0
        return min(1.0, hits * 0.09 + stat_hits * 0.25 + r_bonus)

    def claim_guidance(self) -> str:
        return (
            "重点抽取：样本量 N 与分组人数、主要结局指标（均值 ± SD / 中位数 IQR / 95% CI）、"
            "统计检验方法与报告值（t/F/χ²/df/p 值）、纳入排除标准及生物重复数。"
        )

    def tolerance_rule(self, param_key: str, claim_type: ClaimType) -> ToleranceRule:
        if claim_type == ClaimType.STATISTICAL_TEST:
            return ToleranceRule(
                rel_tol=0.01, abs_tol=0.001, alpha=0.05,
                source="biomed_stats:statistical_recompute",
            )
        # 生物/临床实验天然存在个体与批次变异，无自声明 SD 时给 5% 相对带并优先走 Tier 1/Tier 2 统计检验
        return ToleranceRule(
            rel_tol=0.05, abs_tol=0.0, sigma_mult=2.0, alpha=0.05,
            max_conditional_rel=0.25, source="biomed_stats:biological_variance",
        )

    def run_checks(
        self,
        paper: PaperInfo,
        code: Optional[CodeInfo] = None,
        tabular: Optional[dict] = None,
    ) -> list[dict]:
        checks: list[dict] = []
        for page_no, txt in (paper.page_texts or []):
            # 1) Student-t 统计量复算（兼容 t(df) 与 PDF 下标展开 t28）
            for m in _T_STAT_RE.finditer(txt):
                df = _fnum(m.group(1) or m.group(2))
                t_val, op, p_str = _fnum(m.group(3)), m.group(4), m.group(5)
                if df <= 0:
                    continue
                comp_p = student_t_two_tailed_p(t_val, df)
                verdict, reason = _compare_p_value(comp_p, op, _fnum(p_str), p_str)
                checks.append({
                    "pack": self.id,
                    "check_id": f"stat_t_p{page_no}_{m.start()}",
                    "title": f"t 检验 p 值复算（t({df:g})={t_val:g}, p{op}{p_str}）",
                    "verdict": verdict,
                    "reason": reason,
                    "location": f"Page {page_no}",
                    "snippet": re.sub(r"\s+", " ", m.group(0)),
                    "metrics": {"test": "t", "df": df, "stat": t_val, "reported_p": _fnum(p_str), "computed_p": round(comp_p, 6)},
                })

            # 2) F 检验复算（兼容 F(df1,df2) 与 PDF 下标展开 F2,45）
            for m in _F_STAT_RE.finditer(txt):
                df1 = _fnum(m.group(1) or m.group(3))
                df2 = _fnum(m.group(2) or m.group(4))
                f_val, op, p_str = _fnum(m.group(5)), m.group(6), m.group(7)
                if df1 <= 0 or df2 <= 0:
                    continue
                comp_p = f_test_upper_p(f_val, df1, df2)
                verdict, reason = _compare_p_value(comp_p, op, _fnum(p_str), p_str)
                checks.append({
                    "pack": self.id,
                    "check_id": f"stat_f_p{page_no}_{m.start()}",
                    "title": f"F 检验 p 值复算（F({df1:g},{df2:g})={f_val:g}, p{op}{p_str}）",
                    "verdict": verdict,
                    "reason": reason,
                    "location": f"Page {page_no}",
                    "snippet": re.sub(r"\s+", " ", m.group(0)),
                    "metrics": {"test": "F", "df1": df1, "df2": df2, "stat": f_val, "reported_p": _fnum(p_str), "computed_p": round(comp_p, 6)},
                })

            # 3) 卡方检验复算
            for m in _CHI2_STAT_RE.finditer(txt):
                df, c_val, op, p_str = _fnum(m.group(1)), _fnum(m.group(2)), m.group(3), m.group(4)
                comp_p = chi2_upper_p(c_val, df)
                verdict, reason = _compare_p_value(comp_p, op, _fnum(p_str), p_str)
                checks.append({
                    "pack": self.id,
                    "check_id": f"stat_chi2_p{page_no}_{m.start()}",
                    "title": f"卡方检验 p 值复算（χ²({df:g})={c_val:g}, p{op}{p_str}）",
                    "verdict": verdict,
                    "reason": reason,
                    "location": f"Page {page_no}",
                    "snippet": m.group(0),
                    "metrics": {"test": "chi2", "df": df, "stat": c_val, "reported_p": _fnum(p_str), "computed_p": round(comp_p, 6)},
                })

            # 3b) Pearson r 相关检验复算（r(df) -> t = r*sqrt(df/(1-r^2)) -> 双尾 p）
            for m in _R_STAT_RE.finditer(txt):
                df, r_val, op, p_str = _fnum(m.group(1)), _fnum(m.group(2)), m.group(3), m.group(4)
                if abs(r_val) >= 1.0 or df <= 0:
                    continue
                t_eq = r_val * math.sqrt(df / max(1e-12, 1.0 - r_val * r_val))
                comp_p = student_t_two_tailed_p(t_eq, df)
                verdict, reason = _compare_p_value(comp_p, op, _fnum(p_str), p_str)
                checks.append({
                    "pack": self.id,
                    "check_id": f"stat_r_p{page_no}_{m.start()}",
                    "title": f"Pearson r 检验 p 值复算（r({df:g})={r_val:g}, p{op}{p_str}）",
                    "verdict": verdict,
                    "reason": reason,
                    "location": f"Page {page_no}",
                    "snippet": m.group(0),
                    "metrics": {"test": "r", "df": df, "stat": r_val, "reported_p": _fnum(p_str), "computed_p": round(comp_p, 6)},
                })

            # 3c) 概率上界违背检查（p > 1.0 属明显统计录入错误）
            for m in _BAD_PVAL_RE.finditer(txt):
                val = _fnum(m.group(1))
                if 1.0 < val <= 10.0:
                    ctx = txt[max(0, m.start() - 30):min(len(txt), m.end() + 30)].replace("\n", " ")
                    if any(w in ctx.lower() for w in ("stat", "signif", "test", "anova", "t(", "f(", "wilcoxon", "ci", "diff")):
                        checks.append({
                            "pack": self.id,
                            "check_id": f"stat_badp_p{page_no}_{m.start()}",
                            "title": f"概率取值上界异常（p={m.group(1)} > 1）",
                            "verdict": ToleranceVerdict.HARD_CONFLICT.value,
                            "reason": f"报告值 p={val:g} 超出合法概率区间 [0, 1]，疑似小数点错位或录入笔误",
                            "location": f"Page {page_no}",
                            "snippet": ctx,
                            "metrics": {"reported_p": val},
                        })

            # 4) GRIM 均值合法性检验
            for m in _GRIM_RE.finditer(txt):
                mean_str, n_val = m.group(1), int(m.group(2))
                ok, reason = check_grim(mean_str, n_val)
                checks.append({
                    "pack": self.id,
                    "check_id": f"grim_p{page_no}_{m.start()}",
                    "title": f"GRIM 均值合法性检验（M={mean_str}, N={n_val}）",
                    "verdict": (ToleranceVerdict.EXACT_MATCH.value if ok
                                else ToleranceVerdict.HARD_CONFLICT.value),
                    "reason": reason,
                    "location": f"Page {page_no}",
                    "snippet": m.group(0),
                    "metrics": {"mean": mean_str, "n": n_val, "grim_ok": ok},
                })
        return checks
