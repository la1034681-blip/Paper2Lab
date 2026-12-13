"""V3 跨学科科学容差与双轨自纠错可视化组件（纯 HTML/SVG，无 JS，零副作用）。

职责：
  - 渲染 7 态柔性科学一致性徽章（EXACT_MATCH / WITHIN_TOLERANCE / STATISTICALLY_COMPATIBLE / ...）；
  - 渲染 SVG/CSS 容差刻度条（直观展示论文中心值 ± 合理误差带 与 实测落点的相对位置）；
  - 渲染激活的学科规则包（Domain Packs）、静态配置图、原始数据表多样本统计、
    学科确定性校验（StatCheck / GRIM / 化学物理边界 / FP16 下溢）、
    开放声明 L1-L3 自纠错轨迹，以及显式隔离的「语义待复核线索」区块。
"""
from __future__ import annotations

import html as _html
from typing import Any, Optional

from .models import ToleranceVerdict

V3_CSS = """<style>
.v3-wrap{margin:10px 0 14px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;}
.v3-card{background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;margin-bottom:12px;
  box-shadow:0 1px 3px rgba(15,23,42,.04);}
.v3-hd{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px;flex-wrap:wrap;}
.v3-title{font-size:14px;font-weight:700;color:#0f172a;display:flex;align-items:center;gap:6px;}
.v3-sub{font-size:12px;color:#64748b;}
.v3-pills{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 6px;}
.v3-pill{display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:999px;
  font-size:12px;font-weight:600;border:1px solid #cbd5e1;background:#f8fafc;color:#1e293b;}
.v3-pill.ok{background:#ecfdf5;border-color:#a7f3d0;color:#065f46;}
.v3-pill.info{background:#eff6ff;border-color:#bfdbfe;color:#1d4ed8;}
.v3-pill.warn{background:#fffbeb;border-color:#fde68a;color:#92400e;}
.v3-pill.err{background:#fef2f2;border-color:#fecaca;color:#991b1b;}
.v3-pill.iso{background:#f5f3ff;border-color:#ddd6fe;color:#5b21b6;}
.v3-tbl{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px;}
.v3-tbl th{text-align:left;padding:7px 8px;background:#f8fafc;color:#475569;
  border-bottom:1px solid #e2e8f0;font-weight:600;}
.v3-tbl td{padding:7px 8px;border-bottom:1px solid #f1f5f9;color:#1e293b;vertical-align:top;}
.v3-gauge{margin:6px 0 4px;padding:8px 10px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;}
.v3-gauge-row{display:flex;justify-content:space-between;font-size:11.5px;color:#475569;margin-bottom:4px;}
.v3-track{position:relative;height:14px;background:#e2e8f0;border-radius:7px;overflow:visible;}
.v3-band{position:absolute;top:0;height:14px;background:rgba(16,185,129,.28);border:1px solid #10b981;border-radius:7px;}
.v3-mid{position:absolute;top:-2px;width:2px;height:18px;background:#0f766e;}
.v3-dot{position:absolute;top:-2px;width:10px;height:18px;border-radius:5px;transform:translateX(-50%);}
.v3-dot.ok{background:#10b981;border:2px solid #064e3b;}
.v3-dot.warn{background:#f59e0b;border:2px solid #78350f;}
.v3-dot.err{background:#ef4444;border:2px solid #7f1d1d;}
.v3-clue{border-left:3px solid #8b5cf6;background:#faf5ff;padding:8px 12px;border-radius:6px;margin:6px 0;font-size:12.5px;color:#3b0764;}
.v3-meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-top:6px;}
.v3-kpi{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:8px 10px;}
.v3-kpi-v{font-size:18px;font-weight:800;color:#0f172a;}
.v3-kpi-l{font-size:11.5px;color:#64748b;margin-top:2px;}
</style>"""

_VERDICT_META: dict[str, tuple[str, str]] = {
    "exact_match": ("精确一致", "ok"),
    "within_tolerance": ("合理误差内一致", "ok"),
    "statistically_compatible": ("统计兼容", "ok"),
    "directional_trend_match": ("趋势/排序一致", "info"),
    "conditional_deviation": ("条件性偏移", "warn"),
    "hard_conflict": ("硬冲突", "err"),
    "indeterminate": ("待判定", "iso"),
}

_PACK_NAMES: dict[str, str] = {
    "ml_simulation": "AI 与计算仿真",
    "chem_materials": "化学与材料科学",
    "biomed_stats": "生物医学与统计实验",
}


def _e(v: Any) -> str:
    return _html.escape("" if v is None else str(v))


def verdict_badge_html(verdict: Any) -> str:
    """将 ToleranceVerdict 或字符串渲染为彩色胶囊徽章。"""
    key = verdict.value if isinstance(verdict, ToleranceVerdict) else str(verdict or "indeterminate")
    zh, tone = _VERDICT_META.get(key, (key, "info"))
    return f"<span class='v3-pill {tone}'>{_e(zh)}</span>"


def tolerance_gauge_html(
    label: str,
    paper_val: float,
    actual_val: float,
    *,
    low: Optional[float] = None,
    high: Optional[float] = None,
    verdict: str = "within_tolerance",
    unit: str = "",
    detail: str = "",
) -> str:
    """绘制可视化容差刻度条：直观对比「论文中心值 ± 误差带」与「实测落点」。"""
    lo = float(low) if low is not None else min(paper_val, actual_val)
    hi = float(high) if high is not None else max(paper_val, actual_val)
    if hi <= lo:
        pad = max(abs(paper_val) * 0.05, 1.0)
        lo, hi = paper_val - pad, paper_val + pad

    span_min = min(lo, actual_val, paper_val)
    span_max = max(hi, actual_val, paper_val)
    margin = max((span_max - span_min) * 0.15, 1e-6)
    vmin, vmax = span_min - margin, span_max + margin
    total = max(vmax - vmin, 1e-9)

    def _pct(x: float) -> float:
        return max(1.0, min(99.0, (x - vmin) / total * 100.0))

    band_l = _pct(lo)
    band_w = max(2.0, _pct(hi) - band_l)
    mid_p = _pct(paper_val)
    act_p = _pct(actual_val)
    dot_cls = (
        "ok" if verdict in ("exact_match", "within_tolerance", "statistically_compatible", "directional_trend_match")
        else ("warn" if verdict == "conditional_deviation" else "err")
    )
    u = f" {_e(unit)}" if unit else ""
    return (
        "<div class='v3-gauge'>"
        f"<div class='v3-gauge-row'><span><b>{_e(label)}</b> · 论文 {paper_val:g}{u} "
        f"（容差带 [{lo:g}, {hi:g}]{u}）</span>"
        f"<span>实测 <b>{actual_val:g}{u}</b> {verdict_badge_html(verdict)}</span></div>"
        "<div class='v3-track'>"
        f"<div class='v3-band' style='left:{band_l:.1f}%;width:{band_w:.1f}%'></div>"
        f"<div class='v3-mid' style='left:{mid_p:.1f}%'></div>"
        f"<div class='v3-dot {dot_cls}' style='left:{act_p:.1f}%'></div>"
        "</div>"
        + (f"<div class='v3-sub' style='margin-top:5px'>{_e(detail)}</div>" if detail else "")
        + "</div>"
    )


def v3_overview_html(audit: Any) -> str:
    """渲染完整的 V3 跨学科科学容差与双轨验真面板 HTML。"""
    if audit is None:
        return V3_CSS + "<div class='v3-card'><div class='v3-sub'>尚未运行审计。</div></div>"

    parts: list[str] = [V3_CSS, "<div class='v3-wrap'>"]

    # 1) 激活学科规则包 + 静态配置图 + 原始数据表概览
    dpacks = list(getattr(audit, "domain_packs", None) or [])
    dscores = dict(getattr(audit, "domain_scores", None) or {})
    cg = dict(getattr(audit, "config_graph", None) or {})
    tab = dict(getattr(audit, "tabular_summary", None) or {})
    dchecks = list(getattr(audit, "domain_checks", None) or [])
    oclaims = list(getattr(audit, "open_claims", None) or [])
    sclues = list(getattr(audit, "semantic_clues", None) or [])
    vsum = dict(getattr(audit, "verifier_summary", None) or {})

    pills = []
    for pid in dpacks:
        zh = _PACK_NAMES.get(pid, pid)
        sc = dscores.get(pid, 0.0)
        pills.append(f"<span class='v3-pill info'>🧬 {_e(zh)} ({sc:.2f})</span>")
    if not pills:
        pills.append("<span class='v3-pill'>默认通用基线</span>")

    parts.append(
        "<div class='v3-card'>"
        "<div class='v3-hd'><div class='v3-title'>🌐 跨学科规则包与多源底座（V3）</div>"
        "<span class='v3-sub'>合理误差内不扣分 · 客观条件偏离单列提示 · 语义线索显式隔离</span></div>"
        f"<div class='v3-pills'>{''.join(pills)}</div>"
        "<div class='v3-meta'>"
        f"<div class='v3-kpi'><div class='v3-kpi-v'>{len(dchecks)}</div><div class='v3-kpi-l'>学科确定性校验</div></div>"
        f"<div class='v3-kpi'><div class='v3-kpi-v'>{len(cg.get('inheritance', []))} / {len(cg.get('expr_evaluated', []))}</div>"
        "<div class='v3-kpi-l'>配置继承链 / 符号求值</div></div>"
        f"<div class='v3-kpi'><div class='v3-kpi-v'>{len(tab.get('columns', {}))}</div>"
        f"<div class='v3-kpi-l'>原始数据表统计列（{tab.get('row_count', 0)} 行）</div></div>"
        f"<div class='v3-kpi'><div class='v3-kpi-v'>{len(oclaims)} / {len(sclues)}</div>"
        "<div class='v3-kpi-l'>L1-L3 开放声明 / 语义线索</div></div>"
        "</div></div>"
    )

    # 2) 带科学容差判定的 Finding 刻度条展示
    gauges: list[str] = []
    for f in (getattr(audit, "findings", None) or []):
        tv = getattr(f, "tolerance_verdict", None)
        if not tv:
            continue
        if f.paper and f.code and isinstance(f.paper.normalized, (int, float)) and isinstance(f.code.normalized, (int, float)):
            pv = float(f.paper.normalized)
            av = float(f.code.normalized)
            q_dict = getattr(f.paper, "quantity", None) or {}
            lo = q_dict.get("low")
            hi = q_dict.get("high")
            unit = q_dict.get("unit", "")
            gauges.append(tolerance_gauge_html(
                f.display_name, pv, av,
                low=lo, high=hi, verdict=tv.value, unit=unit,
                detail=getattr(f, "tolerance_detail", ""),
            ))
    if gauges:
        parts.append(
            "<div class='v3-card'>"
            "<div class='v3-hd'><div class='v3-title'>📏 科学容差标尺（中心值 ± 误差带 vs 实测落点）</div>"
            f"<span class='v3-sub'>共 {len(gauges)} 项</span></div>"
            + "".join(gauges[:8])
            + "</div>"
        )

    # 3) 学科确定性校验表格（StatCheck / GRIM / 化学边界 / FP16 下溢）
    if dchecks:
        rows_html = []
        for dc in dchecks[:20]:
            rows_html.append(
                "<tr>"
                f"<td><code>{_e(dc.get('pack', ''))}</code></td>"
                f"<td><b>{_e(dc.get('title', ''))}</b></td>"
                f"<td>{verdict_badge_html(dc.get('verdict', 'indeterminate'))}</td>"
                f"<td>{_e(dc.get('reason', ''))}</td>"
                f"<td><code>{_e(dc.get('location', ''))}</code></td>"
                "</tr>"
            )
        parts.append(
            "<div class='v3-card'>"
            f"<div class='v3-hd'><div class='v3-title'>🧪 学科规则包确定性校验（{len(dchecks)} 项）</div>"
            "<span class='v3-sub'>StatCheck p 值复算 · GRIM 均值检验 · 物理守恒与化学身份 · 浮点下溢</span></div>"
            "<table class='v3-tbl'><thead><tr>"
            "<th>规则包</th><th>校验项</th><th>判定</th><th>复算说明</th><th>出处</th>"
            "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table></div>"
        )

    # 4) 静态配置图展开 & 原始数据表多样本统计
    if cg.get("inheritance") or cg.get("expr_evaluated") or tab.get("columns"):
        sub_blocks = []
        if cg.get("inheritance"):
            inh_li = "".join(f"<li><code>{_e(x)}</code></li>" for x in cg["inheritance"][:8])
            sub_blocks.append(f"<div style='margin-bottom:6px'><b>配置继承链：</b><ul style='margin:4px 0 0 18px'>{inh_li}</ul></div>")
        if cg.get("expr_evaluated"):
            ex_li = "".join(
                f"<li><code>{_e(x.get('location',''))}</code>: <code>{_e(x.get('expr',''))}</code> ⇒ <b>{x.get('value')}</b></li>"
                for x in cg["expr_evaluated"][:8]
            )
            sub_blocks.append(f"<div style='margin-bottom:6px'><b>AST 安全符号求值（零执行）：</b><ul style='margin:4px 0 0 18px'>{ex_li}</ul></div>")
        if tab.get("columns"):
            t_rows = []
            for col, st in list(tab["columns"].items())[:8]:
                ci = st.get("ci95") or [st.get("mean", 0), st.get("mean", 0)]
                t_rows.append(
                    f"<tr><td><b>{_e(col)}</b></td><td>{st.get('n', 0)}</td>"
                    f"<td>{st.get('mean', 0):.4g}</td><td>{st.get('sd', 0):.4g}</td>"
                    f"<td>[{ci[0]:.4g}, {ci[1]:.4g}]</td></tr>"
                )
            sub_blocks.append(
                f"<div><b>原始实验数据表 `{_e(tab.get('source', ''))}` 统计摘要：</b>"
                "<table class='v3-tbl'><thead><tr><th>列/指标</th><th>样本量 n</th><th>均值</th><th>样本 SD</th><th>95% CI</th></tr></thead>"
                f"<tbody>{''.join(t_rows)}</tbody></table></div>"
            )
        parts.append(
            "<div class='v3-card'>"
            "<div class='v3-hd'><div class='v3-title'>🗂️ 静态配置图展开与多样本实验数据表</div></div>"
            + "".join(sub_blocks)
            + "</div>"
        )

    # 5) 开放声明 L1-L3 验真与有界自纠错轨迹 + 显式隔离语义线索
    if oclaims or sclues or vsum:
        c_rows = []
        for cl in oclaims[:12]:
            d = cl.to_dict() if hasattr(cl, "to_dict") else dict(cl)
            layers = " → ".join(d.get("verified_layers") or []) or "—"
            c_rows.append(
                f"<tr><td><b>{_e(d.get('subject', ''))}</b></td>"
                f"<td>{verdict_badge_html(d.get('verdict', 'indeterminate'))}</td>"
                f"<td><code>{_e(layers)}</code></td>"
                f"<td>{d.get('repair_rounds', 0)} 轮</td>"
                f"<td>{_e(d.get('verdict_reason', ''))}</td></tr>"
            )
        clue_html = "".join(
            f"<div class='v3-clue'><b>🟣 {_e((c.to_dict() if hasattr(c, 'to_dict') else c).get('subject', ''))}</b> "
            f"（<code>{_e(((c.to_dict() if hasattr(c, 'to_dict') else c).get('paper_evidence') or {}).get('location', ''))}</code>）："
            f"{_e((c.to_dict() if hasattr(c, 'to_dict') else c).get('statement', ''))}</div>"
            for c in sclues[:10]
        )
        parts.append(
            "<div class='v3-card'>"
            "<div class='v3-hd'><div class='v3-title'>🛡️ 双轨开放声明 L1–L3 验真与有界自纠错</div>"
            f"<span class='v3-sub'>来源 `{_e(vsum.get('source', 'rule_fallback'))}` · "
            f"自纠错挽回 {vsum.get('repaired', 0)} 条 · 死循环熔断 {vsum.get('blocked_loop', 0)} 次</span></div>"
            + (
                "<table class='v3-tbl'><thead><tr><th>声明主题</th><th>判定</th><th>验真层</th><th>自纠错</th><th>理由</th></tr></thead>"
                f"<tbody>{''.join(c_rows)}</tbody></table>"
                if c_rows else "<div class='v3-sub'>当前离线/规则模式未触发开放式 LLM 声明抽取，全部核验由确定性规则与 Domain Pack 兜底完成。</div>"
            )
            + (
                "<div style='margin-top:10px'><div class='v3-title' style='font-size:13px'>显式隔离 · 语义级待复核线索（不计入就绪度扣分）</div>"
                + clue_html + "</div>"
                if clue_html else ""
            )
            + "</div>"
        )

    parts.append("</div>")
    return "".join(parts)
