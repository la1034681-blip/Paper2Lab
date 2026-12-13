"""V3 通用科学容差判定内核——突破“纯数值 100% 精确相等”的局限。

核心思想：
  不同学科受物理规律、实验环境、随机性与仪器精度影响，论文表述与实测结果
  存在合理波动是正常现象。本模块按四级优先级（Tier 1 -> Tier 4）确定容差带，
  并输出 7 态柔性一致性结论（`ToleranceVerdict`）：

    Tier 1: 论文自声明不确定度（±SD / ±SE / 95% CI / 范围 [lo, hi] / 不等式）
    Tier 2: 实测重复样本统计检验（纯 Python 实现 Welch t 检验 + 95% CI 覆盖）
    Tier 3: 有效数字舍入精度 & 学科 Domain Pack 容差协议
    Tier 4: 客观实验条件差因剥离（硬件 / 精度 / 温湿度 / 溶剂 / 批次差异 -> CONDITIONAL_DEVIATION）

零外部重依赖：完全基于 Python 标准库 `math` 实现正则不完全 Beta 函数，
支持小样本（n=3, 5）的高精度 Welch t 检验与 Spearman 趋势相关检验。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .models import MeasuredQuantity, ToleranceVerdict
from .units import compatible_dimensions, parse_quantity


# ---------------------------------------------------------------- 容差规则与结果

@dataclass(frozen=True)
class ToleranceRule:
    """学科/场景容差协议。"""
    rel_tol: float = 0.01            # 默认相对容差（如 1%）
    abs_tol: float = 0.0             # 默认绝对容差
    sigma_mult: float = 2.0          # SD 覆盖倍数（默认 2σ ≈ 95%）
    alpha: float = 0.05              # 统计检验显著性水平
    max_conditional_rel: float = 0.20  # 存在客观环境差异时，允许归入 CONDITIONAL_DEVIATION 的最大相对偏移
    trend_min_rho: float = 0.80      # 趋势一致性最小 Spearman 相关系数
    source: str = "default"          # 规则出处（便于报告溯源）


@dataclass
class ToleranceResult:
    """一次科学容差比对的完整可解释产出。"""
    verdict: ToleranceVerdict
    tier: str                        # exact | tier1_paper_uncertainty | tier2_empirical_stats | tier3_domain_policy | tier4_condition_attribution | trend | conflict | indeterminate
    reason: str
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict.value,
            "tier": self.tier,
            "reason": self.reason,
            "metrics": dict(self.metrics),
        }


# ---------------------------------------------------------------- 纯 Python 统计原语（零 scipy 依赖）

def _betacf(a: float, b: float, x: float) -> float:
    """Lentz 连分式计算不完全 Beta 函数核心。"""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def regularized_beta(a: float, b: float, x: float) -> float:
    """正则不完全 Beta 函数 I_x(a, b)，用于精确计算 t / F 分布双尾 p 值。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_tailed_p(t_stat: float, df: float) -> float:
    """Student-t 分布双尾 p 值（纯标准库实现，df > 0）。"""
    if df <= 0:
        return 1.0
    t2 = float(t_stat) ** 2
    x = df / (df + t2)
    p = regularized_beta(df / 2.0, 0.5, x)
    return max(0.0, min(1.0, p))


def f_test_upper_p(f_stat: float, df1: float, df2: float) -> float:
    """F 分布上尾 p 值。"""
    if f_stat <= 0.0 or df1 <= 0.0 or df2 <= 0.0:
        return 1.0
    x = df2 / (df2 + df1 * f_stat)
    p = regularized_beta(df2 / 2.0, df1 / 2.0, x)
    return max(0.0, min(1.0, p))


def chi2_upper_p(chi2_stat: float, df: float) -> float:
    """卡方分布上尾 p 值（通过正态 Wilson-Hilferty 近似与精确级数结合）。"""
    if chi2_stat <= 0.0 or df <= 0.0:
        return 1.0
    # 当 df == 1 时精确等于标准正态双尾：erfc(sqrt(chi2/2))
    if abs(df - 1.0) < 1e-9:
        return math.erfc(math.sqrt(chi2_stat / 2.0))
    # 当 df == 2 时精确等于 exp(-chi2/2)
    if abs(df - 2.0) < 1e-9:
        return math.exp(-chi2_stat / 2.0)
    # 一般自由度用正则上不完全 Gamma Q(df/2, chi2/2)
    a = df / 2.0
    x = chi2_stat / 2.0
    if x < a + 1.0:
        # 级数求 P(a, x)
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(200):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
        p_lower = total * math.exp(-x + a * math.log(x) - math.lgamma(a))
        return max(0.0, min(1.0, 1.0 - p_lower))
    # 连分式求 Q(a, x)
    fpmin = 1.0e-30
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b
    h = d
    for i in range(1, 200):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    q_upper = math.exp(-x + a * math.log(x) - math.lgamma(a)) * h
    return max(0.0, min(1.0, q_upper))


def sample_stats(samples: Sequence[float]) -> dict:
    """计算样本统计量（样本标准差 n-1 口径 + 95% 近似置信区间）。"""
    xs = [float(x) for x in samples]
    n = len(xs)
    if n == 0:
        return {"n": 0}
    mean = sum(xs) / n
    if n == 1:
        return {"n": 1, "mean": mean, "sd": 0.0, "se": 0.0, "ci95": (mean, mean)}
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    sd = math.sqrt(max(0.0, var))
    se = sd / math.sqrt(n)
    # 常用自由度 t_{0.975, df} 查表（小样本准确，大样本收敛到 1.96）
    _t95 = {
        1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
        6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        15: 2.131, 20: 2.086, 30: 2.042,
    }
    df = n - 1
    if df in _t95:
        t_crit = _t95[df]
    elif df < 30:
        # 线性插值最近两档
        keys = sorted(_t95)
        lo_k = max(k for k in keys if k < df)
        hi_k = min(k for k in keys if k > df)
        t_crit = _t95[lo_k] + (_t95[hi_k] - _t95[lo_k]) * (df - lo_k) / (hi_k - lo_k)
    else:
        t_crit = 1.96
    half = t_crit * se
    return {
        "n": n, "mean": mean, "sd": sd, "se": se,
        "ci95": (mean - half, mean + half),
        "min": min(xs), "max": max(xs),
    }


# ---------------------------------------------------------------- 尺度对齐助手

def _align_numeric_values(
    pq: MeasuredQuantity, aq: MeasuredQuantity
) -> tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], str]:
    """把两个兼容量纲的 MeasuredQuantity 统一到同一数值坐标系（SI 或百分比尺度）。

    返回 `(pv, av, pu, au, plo, phi, alo, ahi, unit_label)`。
    """
    # 特殊：百分比 vs 小数比例（例如 94.3% vs 0.943）
    if pq.dimension == "percentage" and aq.dimension == "dimensionless":
        if aq.value is not None and 0.0 <= abs(aq.value) <= 1.0 and (pq.value is not None and abs(pq.value) > 1.0):
            # 把小数侧放大 100 倍统一到百分比
            scale = 100.0
            return (
                pq.value, aq.value * scale,
                pq.uncertainty, (aq.uncertainty * scale if aq.uncertainty is not None else None),
                pq.low, pq.high,
                (aq.low * scale if aq.low is not None else None),
                (aq.high * scale if aq.high is not None else None),
                "%",
            )
    if aq.dimension == "percentage" and pq.dimension == "dimensionless":
        if pq.value is not None and 0.0 <= abs(pq.value) <= 1.0 and (aq.value is not None and abs(aq.value) > 1.0):
            scale = 100.0
            return (
                pq.value * scale, aq.value,
                (pq.uncertainty * scale if pq.uncertainty is not None else None), aq.uncertainty,
                (pq.low * scale if pq.low is not None else None),
                (pq.high * scale if pq.high is not None else None),
                aq.low, aq.high,
                "%",
            )

    # 常规物理量纲：双方都有同维度 SI 值则直接用 SI 值（如 25 °C -> 298.15 K vs 298.15 K）
    if pq.dimension and aq.dimension and pq.dimension == aq.dimension and pq.dimension != "dimensionless":
        return (
            pq.si_value, aq.si_value,
            pq.si_uncertainty, aq.si_uncertainty,
            pq.si_low, pq.si_high,
            aq.si_low, aq.si_high,
            pq.si_unit or pq.unit,
        )

    # 一方带单位、另一方无量纲：用原始数值比对（如代码 `temp = 25` vs 论文 `25 °C`）
    return (
        pq.value, aq.value,
        pq.uncertainty, aq.uncertainty,
        pq.low, pq.high,
        aq.low, aq.high,
        pq.unit or aq.unit,
    )


def _condition_diffs(cond_a: dict, cond_b: dict) -> list[str]:
    """检测两侧客观实验条件差异（硬件 / 精度 / 温度 / 溶剂 / 批次 / 仪器）。"""
    diffs: list[str] = []
    if not cond_a or not cond_b:
        return diffs
    for k in sorted(set(cond_a) & set(cond_b)):
        va = str(cond_a[k]).strip()
        vb = str(cond_b[k]).strip()
        if va and vb and va.lower() != vb.lower():
            diffs.append(f"{k}: 论文 `{va}` vs 实测 `{vb}`")
    return diffs


# ---------------------------------------------------------------- 核心比对接口

def compare_quantities(
    paper_raw: Any,
    actual_raw: Any,
    *,
    empirical_samples: Optional[Sequence[float]] = None,
    domain_rule: Optional[ToleranceRule] = None,
    conditions_paper: Optional[dict] = None,
    conditions_actual: Optional[dict] = None,
) -> ToleranceResult:
    """按 Tier 1 -> Tier 4 优先级执行科学量柔性一致性比对。"""
    rule = domain_rule or ToleranceRule()
    pq = paper_raw if isinstance(paper_raw, MeasuredQuantity) else parse_quantity(paper_raw, conditions=conditions_paper)
    aq = actual_raw if isinstance(actual_raw, MeasuredQuantity) else parse_quantity(actual_raw, conditions=conditions_actual)

    if pq is None or aq is None:
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="indeterminate",
            reason="至少一侧无法解析为有效科学量，跳过数值容差判定",
        )

    # 0) 量纲冲突检查
    if not compatible_dimensions(pq, aq):
        return ToleranceResult(
            verdict=ToleranceVerdict.HARD_CONFLICT,
            tier="conflict",
            reason=f"物理量纲不兼容：论文 `{pq.unit}` ({pq.dimension}) vs 对照 `{aq.unit}` ({aq.dimension})",
            metrics={"paper_dim": pq.dimension, "actual_dim": aq.dimension},
        )

    pv, av, pu, au, plo, phi, alo, ahi, u_label = _align_numeric_values(pq, aq)
    if pv is None or av is None:
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="indeterminate",
            reason="缺少可比对的数值中心值",
        )

    diff = abs(av - pv)
    rel = diff / max(abs(pv), 1e-12)
    base_metrics = {
        "paper_aligned": pv, "actual_aligned": av,
        "abs_diff": diff, "rel_diff": rel, "unit": u_label,
    }

    # 1) 不等式约束（如论文声明 p < 0.05 或 >= 90%）
    if pq.comparator in ("<", "<=", ">", ">="):
        ok = (
            (pq.comparator == "<" and av < pv)
            or (pq.comparator == "<=" and av <= pv + 1e-12)
            or (pq.comparator == ">" and av > pv)
            or (pq.comparator == ">=" and av >= pv - 1e-12)
        )
        if ok:
            return ToleranceResult(
                verdict=ToleranceVerdict.WITHIN_TOLERANCE,
                tier="tier1_paper_uncertainty",
                reason=f"实测值 {av:g} {u_label} 满足论文不等式声明 `{pq.comparator} {pv:g} {u_label}`",
                metrics=base_metrics,
            )
        return ToleranceResult(
            verdict=ToleranceVerdict.HARD_CONFLICT,
            tier="conflict",
            reason=f"实测值 {av:g} {u_label} 不满足论文不等式声明 `{pq.comparator} {pv:g} {u_label}`",
            metrics=base_metrics,
        )

    # 2) 精确一致（仅对单点声明适用；区间声明如 10-20 min 走 Tier 1 区间覆盖）
    if pq.comparator != "range" and diff <= max(abs(pv), abs(av), 1.0) * 1e-9:
        unit_note = (f"（经单位换算至 {u_label} 后精确相等）"
                     if pq.unit and aq.unit and pq.unit != aq.unit else "")
        return ToleranceResult(
            verdict=ToleranceVerdict.EXACT_MATCH,
            tier="exact",
            reason=f"两侧数值精确一致（{pv:g} {u_label}）{unit_note}",
            metrics=base_metrics,
        )

    # 3) Tier 1: 论文自声明区间 / 不确定度（最高优先级）
    if pq.uncertainty_kind in ("range", "ci95") and plo is not None and phi is not None:
        if plo - 1e-12 <= av <= phi + 1e-12:
            return ToleranceResult(
                verdict=ToleranceVerdict.WITHIN_TOLERANCE,
                tier="tier1_paper_uncertainty",
                reason=f"实测值 {av:g} {u_label} 落在论文声明区间 [{plo:g}, {phi:g}] {u_label} 内",
                metrics={**base_metrics, "band": [plo, phi]},
            )
        # 两侧都是区间：检查是否有重叠
        if alo is not None and ahi is not None and not (ahi < plo or alo > phi):
            return ToleranceResult(
                verdict=ToleranceVerdict.WITHIN_TOLERANCE,
                tier="tier1_paper_uncertainty",
                reason=f"实测区间 [{alo:g}, {ahi:g}] 与论文区间 [{plo:g}, {phi:g}] {u_label} 存在重叠",
                metrics={**base_metrics, "paper_band": [plo, phi], "actual_band": [alo, ahi]},
            )
    elif pu is not None and pu > 0:
        # SD / SE: 允许 k 倍合成不确定度（SD 默认 2σ，SE 默认 1.96*SE）
        k = 1.96 if pq.uncertainty_kind == "se" else rule.sigma_mult
        combined = math.sqrt(pu * pu + (au * au if au else 0.0))
        bound = k * combined
        if diff <= bound + 1e-12:
            return ToleranceResult(
                verdict=ToleranceVerdict.WITHIN_TOLERANCE,
                tier="tier1_paper_uncertainty",
                reason=(f"偏差 {diff:.4g} {u_label} 落在论文自声明不确定度带 ±{bound:.4g} "
                        f"（{k:g}×合成{pq.uncertainty_kind.upper() or 'SD'}）内"),
                metrics={**base_metrics, "bound": bound, "sigma_mult": k},
            )

    # 4) Tier 2: 实测重复样本统计检验（Welch t 检验 / 单样本 t 检验）
    if empirical_samples and len(empirical_samples) >= 2:
        st = sample_stats(empirical_samples)
        emp_mean = st["mean"]
        emp_sd = st["sd"]
        emp_n = st["n"]
        # 比较论文均值 vs 实测样本分布
        if pu is not None and pu > 0 and pq.conditions.get("n"):
            paper_n = max(2, int(pq.conditions["n"]))
            stat_res = compare_statistical_claim(
                pv, pu, paper_n, empirical_samples, alpha=rule.alpha,
            )
            if stat_res.verdict == ToleranceVerdict.STATISTICALLY_COMPATIBLE:
                return stat_res
        else:
            # 单样本 t 检验（检验实测样本均值是否与论文标称值 pv 无显著差异）
            se = st["se"]
            if se > 1e-12:
                t_stat = abs(emp_mean - pv) / se
                p_val = student_t_two_tailed_p(t_stat, emp_n - 1)
                if p_val >= rule.alpha:
                    return ToleranceResult(
                        verdict=ToleranceVerdict.STATISTICALLY_COMPATIBLE,
                        tier="tier2_empirical_stats",
                        reason=(f"基于 {emp_n} 次实测样本（均值 {emp_mean:.4g}, SD {emp_sd:.4g}），"
                                f"单样本 t 检验 p={p_val:.3f} >= {rule.alpha}，与论文值 {pv:g} 统计兼容"),
                        metrics={**base_metrics, "t_stat": t_stat, "df": emp_n - 1,
                                 "p_value": p_val, "ci95": list(st["ci95"])},
                    )

    # 5) Tier 3: 有效数字舍入精度 & 学科 Domain Pack 容差协议
    # 5a) 近似标记（≈ / ~）给予至少 5% 宽松带或领域容差
    if pq.comparator == "approx" and rel <= max(0.05, rule.rel_tol):
        return ToleranceResult(
            verdict=ToleranceVerdict.WITHIN_TOLERANCE,
            tier="tier3_domain_policy",
            reason=f"论文采用近似表述 `{pq.raw}`，相对偏差 {rel:.2%} 在近似允许带内",
            metrics=base_metrics,
        )
    # 5b) 有效数字半末位舍入（仅当双方同原单位且论文有明确小数位）
    if (pq.sig_decimals is not None and pq.sig_decimals > 0
            and (pq.unit == aq.unit or not aq.unit)):
        half_ulp = 0.5 * (10.0 ** (-pq.sig_decimals))
        if abs(aq.value - pq.value) <= half_ulp + 1e-12:
            return ToleranceResult(
                verdict=ToleranceVerdict.WITHIN_TOLERANCE,
                tier="tier3_domain_policy",
                reason=f"按论文声明的 {pq.sig_decimals} 位有效小数四舍五入后完全一致（半末位误差 ±{half_ulp:g}）",
                metrics={**base_metrics, "rounding_tol": half_ulp},
            )
    # 5c) Domain Pack 显式容差
    if (rule.abs_tol > 0 and diff <= rule.abs_tol + 1e-12) or (rule.rel_tol > 0 and rel <= rule.rel_tol + 1e-12):
        return ToleranceResult(
            verdict=ToleranceVerdict.WITHIN_TOLERANCE,
            tier="tier3_domain_policy",
            reason=(f"偏差（绝对 {diff:.4g} / 相对 {rel:.2%}）落在 `{rule.source}` "
                    f"容差协议（rel≤{rule.rel_tol:.1%}, abs≤{rule.abs_tol:g}）内"),
            metrics={**base_metrics, "rule_source": rule.source,
                     "rel_tol": rule.rel_tol, "abs_tol": rule.abs_tol},
        )

    # 6) Tier 4: 客观实验条件差异归因（避免把环境/硬件/批次差异判成“错误”）
    c_paper = dict(pq.conditions or {})
    if conditions_paper:
        c_paper.update(conditions_paper)
    c_actual = dict(aq.conditions or {})
    if conditions_actual:
        c_actual.update(conditions_actual)
    cond_diffs = _condition_diffs(c_paper, c_actual)
    if cond_diffs and rel <= rule.max_conditional_rel:
        return ToleranceResult(
            verdict=ToleranceVerdict.CONDITIONAL_DEVIATION,
            tier="tier4_condition_attribution",
            reason=(f"实测值偏离 {rel:.2%}，但检测到客观实验条件差异（{'；'.join(cond_diffs)}），"
                    "按条件性偏离提示，不判定为硬冲突"),
            metrics={**base_metrics, "condition_diffs": cond_diffs},
        )

    # 7) 兜底判定为硬冲突
    return ToleranceResult(
        verdict=ToleranceVerdict.HARD_CONFLICT,
        tier="conflict",
        reason=(f"偏差（绝对 {diff:.4g} {u_label} / 相对 {rel:.2%}）超出论文不确定度与 "
                f"`{rule.source}` 容差带，且未发现可解释的客观条件差异"),
        metrics=base_metrics,
    )


def compare_statistical_claim(
    paper_mean: float,
    paper_sd: float,
    paper_n: int,
    actual_samples: Sequence[float],
    *,
    alpha: float = 0.05,
) -> ToleranceResult:
    """Welch 两样本 t 检验：核验实测重复样本与论文报告的 (μ, SD, n) 是否统计兼容。"""
    if paper_n < 2 or len(actual_samples) < 2:
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="indeterminate",
            reason="统计检验要求两侧样本量均 >= 2",
        )
    st = sample_stats(actual_samples)
    m2, sd2, n2 = st["mean"], st["sd"], st["n"]
    v1 = (paper_sd ** 2) / paper_n
    v2 = (sd2 ** 2) / n2
    denom = math.sqrt(v1 + v2)
    if denom <= 1e-12:
        same = abs(paper_mean - m2) <= 1e-9
        return ToleranceResult(
            verdict=ToleranceVerdict.EXACT_MATCH if same else ToleranceVerdict.HARD_CONFLICT,
            tier="tier2_empirical_stats",
            reason="两侧方差均为 0，按均值直接比对",
            metrics={"paper_mean": paper_mean, "actual_mean": m2},
        )
    t_stat = abs(paper_mean - m2) / denom
    # Welch-Satterthwaite 有效自由度
    df_num = (v1 + v2) ** 2
    df_den = ((v1 ** 2) / (paper_n - 1)) + ((v2 ** 2) / (n2 - 1))
    df = df_num / df_den if df_den > 0 else float(min(paper_n, n2) - 1)
    p_val = student_t_two_tailed_p(t_stat, df)
    metrics = {
        "paper_mean": paper_mean, "paper_sd": paper_sd, "paper_n": paper_n,
        "actual_mean": m2, "actual_sd": sd2, "actual_n": n2,
        "t_stat": t_stat, "df": df, "p_value": p_val, "alpha": alpha,
    }
    if p_val >= alpha:
        return ToleranceResult(
            verdict=ToleranceVerdict.STATISTICALLY_COMPATIBLE,
            tier="tier2_empirical_stats",
            reason=(f"Welch 两样本 t 检验：t={t_stat:.3f}, df={df:.1f}, p={p_val:.3f} >= {alpha}，"
                    "实测分布与论文报告统计兼容"),
            metrics=metrics,
        )
    return ToleranceResult(
        verdict=ToleranceVerdict.HARD_CONFLICT,
        tier="conflict",
        reason=(f"Welch 两样本 t 检验：t={t_stat:.3f}, df={df:.1f}, p={p_val:.4g} < {alpha}，"
                "实测分布与论文报告存在统计显著差异"),
        metrics=metrics,
    )


def _ranks(vals: Sequence[float]) -> list[float]:
    """计算平均秩（处理并列值）。"""
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    out = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            out[indexed[k][0]] = avg_rank
        i = j + 1
    return out


def spearman_rho(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """纯标准库 Spearman 秩相关系数。"""
    n = len(xs)
    if n != len(ys) or n < 3:
        return None
    rx = _ranks(xs)
    ry = _ranks(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 0.0 or dy <= 0.0:
        return None
    return num / (dx * dy)


def compare_trends(
    paper_series: Sequence[float],
    actual_series: Sequence[float],
    *,
    expected_direction: Optional[str] = None,
    min_rho: float = 0.80,
) -> ToleranceResult:
    """趋势与排序一致性核验——即使绝对基线受环境偏移，只要规律/单调性一致即认可。"""
    ps = [float(x) for x in paper_series]
    as_ = [float(x) for x in actual_series]
    if expected_direction in ("up", "increasing", "down", "decreasing") and len(as_) >= 3:
        idx = list(range(len(as_)))
        rho_dir = spearman_rho(idx, as_)
        if rho_dir is None:
            return ToleranceResult(
                verdict=ToleranceVerdict.INDETERMINATE,
                tier="trend",
                reason="实测序列为常数列，无法判定单调趋势",
            )
        want_up = expected_direction in ("up", "increasing")
        aligned = rho_dir >= min_rho if want_up else rho_dir <= -min_rho
        reversed_ = rho_dir <= -0.3 if want_up else rho_dir >= 0.3
        if aligned:
            return ToleranceResult(
                verdict=ToleranceVerdict.DIRECTIONAL_TREND_MATCH,
                tier="trend",
                reason=f"实测序列单调趋势与论文声明（{expected_direction}）一致（Spearman ρ={rho_dir:.3f}）",
                metrics={"spearman_rho": rho_dir, "expected_direction": expected_direction},
            )
        if reversed_:
            return ToleranceResult(
                verdict=ToleranceVerdict.HARD_CONFLICT,
                tier="conflict",
                reason=f"实测序列趋势与论文声明（{expected_direction}）方向反转（Spearman ρ={rho_dir:.3f}）",
                metrics={"spearman_rho": rho_dir, "expected_direction": expected_direction},
            )
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="trend",
            reason=f"实测序列未呈现明确单调趋势（Spearman ρ={rho_dir:.3f}），待人工核对",
            metrics={"spearman_rho": rho_dir, "expected_direction": expected_direction},
        )

    if len(ps) != len(as_) or len(ps) < 3:
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="trend",
            reason="趋势比对至少需要 3 对成对数据点",
        )
    rho = spearman_rho(ps, as_)
    if rho is None:
        return ToleranceResult(
            verdict=ToleranceVerdict.INDETERMINATE,
            tier="trend",
            reason="序列方差为 0，无法计算秩相关",
        )
    if rho >= min_rho:
        return ToleranceResult(
            verdict=ToleranceVerdict.DIRECTIONAL_TREND_MATCH,
            tier="trend",
            reason=f"两组曲线变化趋势与排序高度一致（Spearman ρ={rho:.3f} >= {min_rho}）",
            metrics={"spearman_rho": rho, "n": len(ps)},
        )
    if rho <= -0.3:
        return ToleranceResult(
            verdict=ToleranceVerdict.HARD_CONFLICT,
            tier="conflict",
            reason=f"实测趋势与论文曲线方向相反（Spearman ρ={rho:.3f}）",
            metrics={"spearman_rho": rho, "n": len(ps)},
        )
    return ToleranceResult(
        verdict=ToleranceVerdict.CONDITIONAL_DEVIATION,
        tier="trend",
        reason=f"实测趋势相关性偏弱（Spearman ρ={rho:.3f}），可能受环境/噪声干扰",
        metrics={"spearman_rho": rho, "n": len(ps)},
    )
