"""学科规则包 2：化学与材料科学（chem_materials）。

职责：
  - 桥接并复用既有 `paper2lab/chem.py`（分子式配平、IUPAC 分子量按作者精度复算、CAS 校验位、SMILES 体检）；
  - 新增化学/材料物理边界与反应条件核查：
    1. 产率/转化率/选择性物理区间检验（不允许 >100% 或 <0%）；
    2. 温度绝对零度物理下界检验（不允许 < 0 K / < -273.15 °C）；
    3. 为产率、峰位（XRD/FTIR/NMR）、反应温度与浓度提供合理的实验容差带。
"""
from __future__ import annotations

import re
from typing import Optional

from .. import chem as _chem
from ..models import ClaimType, CodeInfo, PaperInfo, ToleranceVerdict
from ..tolerance import ToleranceRule
from ..units import parse_quantity
from .base import DomainPack

_MAT_HINT = re.compile(
    r"(?i)\b(yield|conversion|selectivity|anneal\w*|calcination|catalyst|solvent|"
    r"XRD|XPS|FTIR|NMR|TGA|DSC|SEM|TEM|band\s*gap|electrolyte|molar|mmol|wt\s*%|"
    r"pH|crystal|polymer|alloy|synthesis)\b|"
    r"产率|转化率|选择性|退火|煅烧|催化剂|溶剂|表征|带隙|摩尔|晶格|合成"
)
_YIELD_RE = re.compile(
    r"(?i)(?:\byield\b|\bconversion\b|\bselectivity\b|产率|转化率|选择性)"
    r"\s*(?:of|was|is|=|:|为|达|达到)?\s*"
    r"([+-]?\d+(?:\.\d+)?(?:\s*(?:±|\+/-)\s*\d+(?:\.\d+)?)?\s*%)"
)
_TEMP_RE = re.compile(
    r"(?i)(?:temperature|temp\.?|heated\s+(?:at|to)|annealed\s+at|kept\s+at|温度|加热至|退火)"
    r"[^.;。\n]{0,25}?"
    r"([+-]?\d+(?:\.\d+)?(?:\s*(?:±|\+/-)\s*\d+(?:\.\d+)?)?\s*(?:°C|℃|degC|K\b))"
)


class ChemMaterialsPack(DomainPack):
    id = "chem_materials"
    name = "化学与材料科学"
    description = "覆盖分子式/分子量/CAS/SMILES 确定性核验、产率与绝对零度物理边界、温压浓度量纲与表征峰位容差"

    def detect_score(self, paper_text: str, code_files: list[str]) -> float:
        text = paper_text or ""
        score = 0.0
        if _chem.is_chem_corpus(text) and len(text.strip()) >= 1500:
            score += 0.55
        hits = len(_MAT_HINT.findall(text))
        score += min(0.45, hits * 0.08)
        return min(1.0, score)

    def claim_guidance(self) -> str:
        return (
            "重点抽取：分子式/分子量/CAS/SMILES、反应温度/时间/压强/溶剂/浓度（保留原始单位与 ± 波动）、"
            "产率/转化率/纯度/表征峰位（XRD 2θ / FTIR cm⁻¹ / NMR ppm）及环境氛围（氮气/空气/湿度）。"
        )

    def tolerance_rule(self, param_key: str, claim_type: ClaimType) -> ToleranceRule:
        key = (param_key or "").lower()
        if claim_type == ClaimType.DOMAIN_IDENTITY:
            return ToleranceRule(rel_tol=0.0, abs_tol=0.0, source="chem_materials:identity_exact")
        if any(tok in key for tok in ("yield", "conversion", "selectivity", "purity", "产率", "转化率")):
            # 湿化学产率受纯化、环境与批次波动，默认 ±3 百分点容差
            return ToleranceRule(
                rel_tol=0.04, abs_tol=3.0, sigma_mult=2.0,
                max_conditional_rel=0.20, source="chem_materials:yield_tolerance",
            )
        if any(tok in key for tok in ("temp", "temperature", "温度")):
            return ToleranceRule(
                rel_tol=0.02, abs_tol=2.0, sigma_mult=2.0,
                max_conditional_rel=0.15, source="chem_materials:temperature_tolerance",
            )
        if any(tok in key for tok in ("peak", "wavenumber", "xrd", "ftir", "shift", "峰位")):
            return ToleranceRule(
                rel_tol=0.01, abs_tol=2.0, sigma_mult=2.0,
                max_conditional_rel=0.10, source="chem_materials:spectroscopy_peak",
            )
        return ToleranceRule(
            rel_tol=0.05, abs_tol=0.0, sigma_mult=2.0,
            max_conditional_rel=0.20, source="chem_materials:default_lab_variance",
        )

    def run_checks(
        self,
        paper: PaperInfo,
        code: Optional[CodeInfo] = None,
        tabular: Optional[dict] = None,
    ) -> list[dict]:
        checks: list[dict] = []
        # 1) 复用 chem.py 的确定性身份核验
        raw_items, _stats = _chem.measure(paper)
        items = _chem.judge(raw_items)
        for idx, it in enumerate(items[:8], 1):
            verdict_map = {
                "consistent": ToleranceVerdict.EXACT_MATCH.value,
                "inconsistent": ToleranceVerdict.HARD_CONFLICT.value,
                "invalid": ToleranceVerdict.HARD_CONFLICT.value,
                "undetermined": ToleranceVerdict.INDETERMINATE.value,
            }
            checks.append({
                "pack": self.id,
                "check_id": f"chem_identity_{idx}",
                "title": f"化学身份核验（{it.kind}: {it.value}）",
                "verdict": verdict_map.get(it.status, ToleranceVerdict.INDETERMINATE.value),
                "reason": it.detail or it.computed,
                "location": f"Page {it.page}" if it.page else "论文正文",
                "snippet": it.context,
                "metrics": {"kind": it.kind, "value": it.value, "computed": it.computed},
            })

        # 2) 物理边界确定性核查（产率 [0, 100%] / 温度 >= 0 K，保留违背项与少量已核验通过样本）
        ok_yield_n = 0
        ok_temp_n = 0
        for page_no, txt in (paper.page_texts or []):
            for m in _YIELD_RE.finditer(txt):
                raw_q = re.sub(r"\s+", " ", m.group(1)).strip()
                q = parse_quantity(raw_q)
                if q is None or q.value is None:
                    continue
                start = max(0, m.start() - 40)
                end = min(len(txt), m.end() + 40)
                if q.value < 0.0 or q.value > 100.0:
                    checks.append({
                        "pack": self.id,
                        "check_id": f"chem_yield_bound_p{page_no}_{m.start()}",
                        "title": f"物理上界核查（产率/转化率 = {raw_q}）",
                        "verdict": ToleranceVerdict.HARD_CONFLICT.value,
                        "reason": f"声明值 {q.value:g}% 超出 [0%, 100%] 物理守恒区间，疑似录入或计算错误",
                        "location": f"Page {page_no}",
                        "snippet": txt[start:end].replace("\n", " "),
                        "metrics": {"value": q.value, "bounds": [0.0, 100.0]},
                    })
                elif ok_yield_n < 3:
                    ok_yield_n += 1
                    checks.append({
                        "pack": self.id,
                        "check_id": f"chem_yield_ok_p{page_no}_{m.start()}",
                        "title": f"产率物理守恒核验（{raw_q}）",
                        "verdict": ToleranceVerdict.EXACT_MATCH.value,
                        "reason": f"声明值 {q.value:g}% 位于合法守恒区间 [0%, 100%] 内",
                        "location": f"Page {page_no}",
                        "snippet": txt[start:end].replace("\n", " "),
                        "metrics": {"value": q.value, "bounds": [0.0, 100.0]},
                    })

            for m in _TEMP_RE.finditer(txt):
                raw_q = re.sub(r"\s+", " ", m.group(1)).strip()
                q = parse_quantity(raw_q)
                if q is None or q.si_value is None:
                    continue
                start = max(0, m.start() - 40)
                end = min(len(txt), m.end() + 40)
                if q.si_value < 0.0:
                    checks.append({
                        "pack": self.id,
                        "check_id": f"chem_temp_bound_p{page_no}_{m.start()}",
                        "title": f"热力学绝对零度核查（温度 = {raw_q}）",
                        "verdict": ToleranceVerdict.HARD_CONFLICT.value,
                        "reason": f"换算为绝对温度 {q.si_value:.2f} K < 0 K，违背热力学下界",
                        "location": f"Page {page_no}",
                        "snippet": txt[start:end].replace("\n", " "),
                        "metrics": {"si_kelvin": q.si_value},
                    })
                elif ok_temp_n < 3:
                    ok_temp_n += 1
                    checks.append({
                        "pack": self.id,
                        "check_id": f"chem_temp_ok_p{page_no}_{m.start()}",
                        "title": f"热力学温标换算核验（{raw_q}）",
                        "verdict": ToleranceVerdict.EXACT_MATCH.value,
                        "reason": f"已换算至绝对温标 {q.si_value:.2f} K（> 0 K，热力学下界合规）",
                        "location": f"Page {page_no}",
                        "snippet": txt[start:end].replace("\n", " "),
                        "metrics": {"si_kelvin": q.si_value},
                    })
        return checks
