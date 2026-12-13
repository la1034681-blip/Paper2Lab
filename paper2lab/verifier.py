"""V3 三层程序化验真引擎（L1 锚点防伪 / L2 量纲容差复算 / L3 上下文自洽）。

设计铁律：
  1. AI 主导开放式声明抽取与语义对齐，但**任何结论都必须经过 L1 -> L2 -> L3 验真**；
  2. L1 不过（编造页码、原文找不到引文或数值、代码行号越界）直接拦截，0 幻觉放行；
  3. L2 永远由程序独立复算（量纲换算、区间/统计/容差判定），不盲信 AI 的 verdict；
  4. 失败时产出结构化 `VerificationDiagnostic`（错误码 + 反例 + 允许动作），供 `claim_agent` 定向自纠错；
  5. 超出程序确定性边界的高阶语义声明（如定性方法论逻辑），在 L1 锚点核验通过后，
     显式隔离为 `is_semantic_clue=True`，不混入确定性结论与就绪度扣分。
"""
from __future__ import annotations

import re
from typing import Optional

from .domains.base import DomainPack
from .models import (
    ClaimType,
    CodeInfo,
    Confidence,
    Evidence,
    PaperInfo,
    ScientificClaim,
    ToleranceVerdict,
    VerificationDiagnostic,
)
from .tolerance import ToleranceRule, compare_quantities
from .units import compatible_dimensions, parse_quantity

_PAGE_RE = re.compile(r"Page\s*(\d+)", re.IGNORECASE)
_LINE_RE = re.compile(r":(\d+)\s*$")
_AUX_CODE_RE = re.compile(
    r"(^|[/\\_.\-])(test|tests|demo|example|examples|tutorial|sample|tmp)",
    re.IGNORECASE,
)


def _norm_ws(s: str) -> str:
    """归一化空白与常见 PDF 断行连字符，仅用于忠实子串匹配（绝不改数字本身）。"""
    t = re.sub(r"-\s*\n\s*", "", s or "")
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t


def _find_bbox_in_blocks(blocks: list[dict], needle: str) -> Optional[list]:
    """在 PyMuPDF 页文本块缓存中定位匹配片段的归一化 bbox 坐标（为 V4 PDF 高亮打底）。"""
    if not blocks or not needle:
        return None
    n = _norm_ws(needle)
    if len(n) < 2:
        return None
    # 先尝试完整片段匹配，再尝试前 24 字符子串匹配
    probes = [n, n[:24]] if len(n) > 24 else [n]
    for p in probes:
        for blk in blocks:
            bt = _norm_ws(blk.get("text", ""))
            if p and p in bt and blk.get("bbox"):
                return list(blk["bbox"])
    return None


def _verify_l1_paper(ev: Evidence, paper: PaperInfo) -> list[VerificationDiagnostic]:
    """L1 论文侧证据锚点核验：页码可达 + 原文片段真实存在 + 数值未错位 + 回填 bbox。"""
    diags: list[VerificationDiagnostic] = []
    if not ev.location or not (ev.snippet or ev.raw_value):
        diags.append(VerificationDiagnostic(
            layer="L1",
            code="ANCHOR_MISSING",
            message="论文侧证据缺少页码位置或原文片段",
            counterexample="evidence.location 或 snippet 为空",
            allowed_actions=["relocate_anchor", "drop_claim"],
        ))
        return diags

    page_map = {int(pno): txt for pno, txt in (paper.page_texts or [])}
    m = _PAGE_RE.search(ev.location)
    page_no: Optional[int] = int(m.group(1)) if m else None
    if page_no is not None and paper.page_count > 0 and not (1 <= page_no <= paper.page_count):
        diags.append(VerificationDiagnostic(
            layer="L1",
            code="PAGE_OUT_OF_RANGE",
            message=f"论文页码越界：{ev.location}（文档共 {paper.page_count} 页）",
            counterexample=f"合法页码范围为 Page 1 ~ Page {paper.page_count}",
            allowed_actions=["relocate_anchor", "drop_claim"],
        ))
        return diags

    # 原文回查
    if page_no is not None and page_no in page_map:
        page_norm = _norm_ws(page_map[page_no])
        snip_norm = _norm_ws(ev.snippet)
        val_norm = _norm_ws(ev.raw_value)
        snip_ok = bool(snip_norm) and (snip_norm in page_norm or (len(snip_norm) >= 16 and snip_norm[:16] in page_norm))
        val_ok = (not val_norm) or (val_norm in page_norm)
        # 若原始数值带单位/小数，容忍数字本体出现（如 1e-4 / 0.0001）
        if not val_ok and ev.raw_value:
            nums = re.findall(r"\d+(?:\.\d+)?", ev.raw_value)
            val_ok = bool(nums) and all(num in page_norm for num in nums[:2])
        if not snip_ok and not val_ok:
            # 给出邻近真实页提示，辅助 Agent 定向自纠错
            other_pages = [
                p for p, txt in page_map.items()
                if p != page_no and val_norm and val_norm in _norm_ws(txt)
            ]
            hint = f"该数值实际出现在 Page {other_pages[:3]}" if other_pages else f"Page {page_no} 原文中未找到 `{ev.raw_value or ev.snippet[:30]}`"
            diags.append(VerificationDiagnostic(
                layer="L1",
                code="ANCHOR_NOT_FOUND",
                message=f"论文原文回查失败：{ev.location}",
                counterexample=hint,
                allowed_actions=["relocate_anchor", "drop_claim"],
            ))
            return diags

        # 回填 PyMuPDF 块坐标 bbox（如有）
        if ev.bbox is None and paper.page_blocks and page_no in paper.page_blocks:
            ev.bbox = _find_bbox_in_blocks(paper.page_blocks[page_no], ev.snippet or ev.raw_value)
    return diags


def _verify_l1_code(ev: Evidence, code: Optional[CodeInfo]) -> list[VerificationDiagnostic]:
    """L1 代码侧证据锚点核验：文件存在 + 行号不越界 + 片段含声明值。"""
    diags: list[VerificationDiagnostic] = []
    if code is None:
        return diags
    lm = _LINE_RE.search(ev.location or "")
    if lm:
        fname = ev.location[: lm.start()].replace("\\", "/")
        line_no = int(lm.group(1))
        # 兼容正反斜杠键名查找
        file_lines = {k.replace("\\", "/"): v for k, v in (code.file_lines or {}).items()}
        if file_lines and fname not in file_lines:
            # 尝试按 basename 提示正确路径
            base = fname.rsplit("/", 1)[-1]
            cands = [k for k in file_lines if k.endswith("/" + base) or k == base]
            hint = f"仓库中不存在 `{fname}`" + (f"，候选文件：{cands[:3]}" if cands else "")
            diags.append(VerificationDiagnostic(
                layer="L1",
                code="CODE_FILE_NOT_FOUND",
                message=f"代码锚点文件不存在：{ev.location}",
                counterexample=hint,
                allowed_actions=["relocate_anchor", "drop_claim"],
            ))
            return diags
        total = file_lines.get(fname)
        if total is not None and not (1 <= line_no <= total):
            diags.append(VerificationDiagnostic(
                layer="L1",
                code="CODE_LINE_OUT_OF_RANGE",
                message=f"代码行号越界：{ev.location}（该文件共 {total} 行）",
                counterexample=f"合法行号范围 1..{total}",
                allowed_actions=["relocate_anchor", "drop_claim"],
            ))
            return diags
    if ev.raw_value and ev.snippet and _norm_ws(ev.raw_value) not in _norm_ws(ev.snippet):
        nums = re.findall(r"\d+(?:\.\d+)?", ev.raw_value)
        if not (nums and all(n in (ev.snippet or "") for n in nums[:2])):
            diags.append(VerificationDiagnostic(
                layer="L1",
                code="SNIPPET_VALUE_MISMATCH",
                message=f"代码片段中未包含声明值 `{ev.raw_value}`",
                counterexample=f"location={ev.location}, snippet={ev.snippet[:80]}",
                allowed_actions=["relocate_anchor", "drop_claim"],
            ))
    return diags


def verify_claim(
    claim: ScientificClaim,
    *,
    paper: PaperInfo,
    code: Optional[CodeInfo] = None,
    tabular: Optional[dict] = None,
    domain_pack: Optional[DomainPack] = None,
) -> tuple[bool, ScientificClaim, list[VerificationDiagnostic]]:
    """对单条开放式 `ScientificClaim` 执行完整的 L1 -> L2 -> L3 程序化验真。

    返回 `(passed, updated_claim, diagnostics)`。
    """
    claim.verified_layers = []
    claim.diagnostics = []
    all_diags: list[VerificationDiagnostic] = []

    # ---------------- L1: 证据锚点与出处防伪 ----------------
    if claim.paper_evidence is None:
        all_diags.append(VerificationDiagnostic(
            layer="L1",
            code="PAPER_EVIDENCE_MISSING",
            message="开放声明必须提供论文侧可追溯证据",
            counterexample="paper_evidence 为 None",
            allowed_actions=["relocate_anchor", "drop_claim"],
        ))
    else:
        all_diags.extend(_verify_l1_paper(claim.paper_evidence, paper))

    if claim.code_evidence is not None:
        all_diags.extend(_verify_l1_code(claim.code_evidence, code))

    if all_diags:
        claim.diagnostics = all_diags
        claim.confidence = Confidence.INFERRED
        claim.verdict = ToleranceVerdict.INDETERMINATE
        claim.verdict_reason = "L1 证据锚点核验未通过：" + "；".join(d.message for d in all_diags)
        return False, claim, all_diags

    claim.verified_layers.append("L1")

    # ---------------- 高阶语义声明显式隔离 ----------------
    # 若声明本身无定量数值且属于 SEMANTIC_CLAIM / PROTOCOL_STEP，L1 通过即隔离为语义待复核线索
    target_ev = claim.result_evidence or claim.code_evidence
    pq = claim.paper_quantity or (
        parse_quantity(claim.paper_evidence.raw_value, conditions=claim.conditions.get("paper"))
        if claim.paper_evidence and claim.paper_evidence.raw_value else None
    )
    tq = claim.target_quantity or (
        parse_quantity(target_ev.raw_value, conditions=claim.conditions.get("actual"))
        if target_ev and target_ev.raw_value else None
    )
    claim.paper_quantity = pq
    claim.target_quantity = tq
    if claim.paper_evidence and pq is not None:
        claim.paper_evidence.quantity = pq.to_dict()
    if target_ev and tq is not None:
        target_ev.quantity = tq.to_dict()

    if claim.claim_type in (ClaimType.SEMANTIC_CLAIM, ClaimType.PROTOCOL_STEP) and (pq is None or tq is None):
        claim.is_semantic_clue = True
        claim.confidence = Confidence.INFERRED
        claim.verdict = ToleranceVerdict.INDETERMINATE
        claim.tolerance_tier = "semantic_isolated"
        claim.verdict_reason = "高阶语义/协议类声明（L1 出处已核实，超出确定性数值复算边界，已隔离为待复核线索，不计入就绪度扣分）"
        return True, claim, []

    # ---------------- L2: 确定性计算、量纲与科学容差复算 ----------------
    if pq is not None and tq is not None:
        if not compatible_dimensions(pq, tq):
            diag = VerificationDiagnostic(
                layer="L2",
                code="DIMENSION_CONFLICT",
                message=f"两侧物理量纲不兼容：{pq.unit} ({pq.dimension}) vs {tq.unit} ({tq.dimension})",
                counterexample="可能把不同物理量的数值误配对，请重新核对代码/实测侧对应字段",
                allowed_actions=["realign_target", "mark_indeterminate"],
            )
            claim.diagnostics = [diag]
            claim.verdict = ToleranceVerdict.HARD_CONFLICT
            claim.verdict_reason = diag.message
            return False, claim, [diag]

        rule = (
            domain_pack.tolerance_rule(claim.subject, claim.claim_type)
            if domain_pack is not None else ToleranceRule()
        )
        # 查找原始数据表中的同名重复样本
        emp_samples = None
        if tabular and tabular.get("samples"):
            emp_samples = (
                tabular["samples"].get(claim.subject)
                or tabular["samples"].get(claim.subject.lower())
            )
        tres = compare_quantities(
            pq, tq,
            empirical_samples=emp_samples,
            domain_rule=rule,
            conditions_paper=claim.conditions.get("paper"),
            conditions_actual=claim.conditions.get("actual"),
        )
        claim.verdict = tres.verdict
        claim.verdict_reason = tres.reason
        claim.tolerance_tier = tres.tier
        claim.verified_layers.append("L2")
    elif claim.paper_evidence and target_ev:
        # 离散文本类别精确比对（归一化小写去分隔符）
        a = re.sub(r"[\s_\-]+", "", (claim.paper_evidence.raw_value or "").lower())
        b = re.sub(r"[\s_\-]+", "", (target_ev.raw_value or "").lower())
        if a and b:
            if a == b or a in b or b in a:
                claim.verdict = ToleranceVerdict.EXACT_MATCH
                claim.verdict_reason = f"离散取值规范化匹配：`{claim.paper_evidence.raw_value}` ≈ `{target_ev.raw_value}`"
                claim.tolerance_tier = "exact"
            else:
                claim.verdict = ToleranceVerdict.HARD_CONFLICT
                claim.verdict_reason = f"离散取值不一致：论文 `{claim.paper_evidence.raw_value}` vs 对照 `{target_ev.raw_value}`"
                claim.tolerance_tier = "conflict"
            claim.verified_layers.append("L2")
        else:
            claim.is_semantic_clue = True
            claim.confidence = Confidence.INFERRED
            claim.verdict = ToleranceVerdict.INDETERMINATE
            claim.verdict_reason = "缺少可确定性复算的对照取值，降级为语义待复核线索"
            return True, claim, []
    else:
        claim.is_semantic_clue = True
        claim.confidence = Confidence.INFERRED
        claim.verdict = ToleranceVerdict.INDETERMINATE
        claim.verdict_reason = "仅存在单侧论文证据，无代码/实测对照对象，暂不作确定性判定"
        return True, claim, []

    # ---------------- L3: 跨上下文与多候选自洽检查 ----------------
    # 检查 1：代码锚点若落在 test/example/demo 文件且标出硬冲突，触发 SCOPE_CONFLICT 反例
    if (claim.code_evidence is not None
            and _AUX_CODE_RE.search(claim.code_evidence.location or "")
            and claim.verdict == ToleranceVerdict.HARD_CONFLICT):
        diag = VerificationDiagnostic(
            layer="L3",
            code="AUX_CODE_SCOPE_CONFLICT",
            message=f"代码锚点 `{claim.code_evidence.location}` 位于测试/示例目录，不得用于判定主实现硬冲突",
            counterexample="请重新在正式训练/仿真/配置脚本中定位对应实现，或诚实降级为无法判定",
            allowed_actions=["realign_target", "mark_indeterminate"],
        )
        claim.diagnostics = [diag]
        return False, claim, [diag]

    # 检查 2：若两侧声明的实验分组/数据集明确不同却报出 HARD_CONFLICT，触发异组错配诊断
    cp = claim.conditions.get("paper") or {}
    ca = claim.conditions.get("actual") or {}
    for scope_key in ("dataset", "cohort", "group", "experiment_id"):
        vp, va = str(cp.get(scope_key) or "").strip(), str(ca.get(scope_key) or "").strip()
        if vp and va and vp.lower() != va.lower() and claim.verdict == ToleranceVerdict.HARD_CONFLICT:
            diag = VerificationDiagnostic(
                layer="L3",
                code="EXPERIMENT_SCOPE_MISMATCH",
                message=f"实验分组错配（{scope_key}: 论文 `{vp}` vs 对照 `{va}`），禁止跨实验组直接判硬冲突",
                counterexample="请重新对齐到同一实验组/数据集，或标注为条件性偏离",
                allowed_actions=["realign_scope", "mark_conditional", "mark_indeterminate"],
            )
            claim.diagnostics = [diag]
            return False, claim, [diag]

    claim.verified_layers.append("L3")
    claim.confidence = Confidence.CONFIRMED
    return True, claim, []
