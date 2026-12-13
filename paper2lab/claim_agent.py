"""V3 开放式科学声明抽取与有界反例自纠错智能体（Verifier-Guided Self-Correction）。

架构角色：
  - **主轨**：由 AI 智能体主导抽取超出封闭白名单的跨学科科学声明与跨载体语义对齐；
  - **程序验真**：每条候选声明必经 `verifier.verify_claim` 的 L1 -> L2 -> L3 校验；
  - **有界自纠错**：校验不通过时，将结构化反例（`VerificationDiagnostic`）回传给 Agent 定向修复，
    每条最多 `MAX_REPAIR_ROUNDS = 2` 轮，全局最多 `MAX_TOTAL_REPAIR_CALLS = 12` 次，
    并用状态哈希彻底杜绝空转死循环；
  - **诚实兜底**：模型不可用时无缝回落规则主轨；预算耗尽仍不过验真的条目降级为 `unverified_claims`
    并完整留痕；超出确定性边界的高阶语义声明隔离进 `semantic_clues`（不计入就绪度扣分）。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .domains.base import DomainPack
from .models import (
    ClaimType,
    CodeInfo,
    Confidence,
    Evidence,
    PaperInfo,
    ScientificClaim,
    ToleranceVerdict,
)
from .verifier import verify_claim

MAX_REPAIR_ROUNDS = 2
MAX_TOTAL_REPAIR_CALLS = 12
MAX_OPEN_CLAIMS = 12

_VALID_CLAIM_TYPES = {ct.value for ct in ClaimType}


@dataclass
class ClaimAuditBundle:
    """开放声明双轨审计产物包。"""
    verified_claims: list[ScientificClaim] = field(default_factory=list)
    semantic_clues: list[ScientificClaim] = field(default_factory=list)
    unverified_claims: list[ScientificClaim] = field(default_factory=list)
    source: str = "rule_fallback"     # "llm_verified" | "rule_fallback"
    stats: dict = field(default_factory=dict)

    def to_summary_dict(self) -> dict:
        return {
            "source": self.source,
            "verified_count": len(self.verified_claims),
            "semantic_clue_count": len(self.semantic_clues),
            "unverified_count": len(self.unverified_claims),
            **self.stats,
        }


def _claim_signature(c: ScientificClaim) -> str:
    """计算声明核心锚点与取值的指纹，防止自纠错轮次重复给出完全相同的提案（防空转）。"""
    payload = {
        "subject": c.subject,
        "paper_loc": c.paper_evidence.location if c.paper_evidence else "",
        "paper_val": c.paper_evidence.raw_value if c.paper_evidence else "",
        "code_loc": c.code_evidence.location if c.code_evidence else "",
        "code_val": c.code_evidence.raw_value if c.code_evidence else "",
        "res_val": c.result_evidence.raw_value if c.result_evidence else "",
        "conditions": c.conditions,
    }
    return hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _parse_claim_dict(raw: dict, idx: int, default_domain: str) -> Optional[ScientificClaim]:
    """把模型输出的 JSON 对象规范解析为 ScientificClaim（严格防脏数据）。"""
    if not isinstance(raw, dict):
        return None
    subject = str(raw.get("subject") or "").strip()
    statement = str(raw.get("statement") or subject).strip()
    if not subject:
        return None
    ct_raw = str(raw.get("claim_type") or ClaimType.MEASURED_METRIC.value).strip().lower()
    claim_type = ClaimType(ct_raw) if ct_raw in _VALID_CLAIM_TYPES else ClaimType.MEASURED_METRIC

    def _mk_ev(obj: Any, source: str) -> Optional[Evidence]:
        if not isinstance(obj, dict):
            return None
        loc = str(obj.get("location") or "").strip()
        snip = str(obj.get("snippet") or "").strip()
        val = str(obj.get("raw_value") or "").strip()
        if not (loc or snip or val):
            return None
        return Evidence(source=source, location=loc, snippet=snip, raw_value=val, parser="llm_claim")

    p_ev = _mk_ev(raw.get("paper_evidence"), "paper")
    c_ev = _mk_ev(raw.get("code_evidence"), "code")
    r_ev = _mk_ev(raw.get("result_evidence"), "result")

    return ScientificClaim(
        claim_id=str(raw.get("claim_id") or f"claim_{idx}"),
        domain=str(raw.get("domain") or default_domain),
        claim_type=claim_type,
        subject=subject,
        statement=statement[:300],
        paper_evidence=p_ev,
        code_evidence=c_ev,
        result_evidence=r_ev,
        conditions=dict(raw.get("conditions") or {}),
    )


_EXTRACT_PROMPT = """你是跨学科科研可复现性审计的声明抽取与语义对齐智能体。
当前激活学科：{domains}
学科重点关注：
{guidance}

任务：从下方论文摘录、代码配置摘要与实验结果摘要中，抽取最多 {limit} 条**最关键的可核验科学声明**（包括非标准超参、物理/化学反应条件、带 ±SD/CI 的实验指标、统计检验结果、趋势或协议声明）。

硬性纪律（违者将被程序化 L1-L3 验真层拦截）：
1. 每条声明必须给出论文侧 `paper_evidence`：`location` 严格写 `Page N`，`snippet` 必须逐字摘自该页原文，`raw_value` 保留原始单位与 ± 不确定度（如 `25 ± 2 °C`、`82.4 ± 1.2%`）。
2. 若代码或实测有对照项，填入 `code_evidence`（`location` 写 `file:line`）或 `result_evidence`。找不到则留 null，绝不编造。
3. 若存在客观实验条件（硬件/温度/溶剂/样本量/数据集），写入 `conditions: {{"paper": {{...}}, "actual": {{...}}}}`。
4. 不要替程序下最终一致/不一致判决；程序会独立复算。

论文摘录：
{paper_excerpt}

代码与配置摘要：
{code_excerpt}

实测结果摘要：
{result_excerpt}

只输出 JSON：
{{"claims":[{{"subject":"reaction_temperature","domain":"chem_materials","claim_type":"measured_metric","statement":"...","paper_evidence":{{"location":"Page 2","snippet":"...","raw_value":"25 ± 2 °C"}},"code_evidence":null,"result_evidence":{{"location":"tabular","snippet":"...","raw_value":"299.15 K"}},"conditions":{{"paper":{{}},"actual":{{}}}}}}]}}"""


_REPAIR_PROMPT = """你先前提交的科研审计声明未通过程序化验真层检查。请根据下方**结构化反例诊断**做定向修复，或在确实无法定位时返回 {{"action":"drop"}}。

原声明：
{claim_json}

程序化验真诊断（反例）：
{diagnostics_json}

论文相关页摘录：
{paper_excerpt}

硬性纪律：
1. 只能执行诊断中 `allowed_actions` 允许的动作，绝不编造不存在的页码、行号或数值；
2. 若返回修正后的声明，输出 `{{"action":"update","claim":{{...}}}}`；
3. 若原文/代码确实无据可查，输出 `{{"action":"drop","reason":"..."}}`。
只输出 JSON。"""


_SECTION_SCORE_RE = re.compile(
    r"(?i)\b(experiment\w*|implementation|hyperparameter\w*|training\s+detail\w*|method\w*|"
    r"result\w*|evaluation|ablation|table\s*\d+|statistical|p\s*[<≤=]\s*0?\.\d+|"
    r"yield|synthesis|temperature|anneal\w*|clinical|cohort|confidence\s+interval|accuracy|f1)\b|"
    r"±|°C|℃|\bmM\b|\bμM\b|\bANOVA\b|\bt\s*\(\d+\)|实验|方法|结果|表\s*\d+|产率|显著性"
)


def _format_table_previews(tables: list, max_chars: int = 1600) -> str:
    """将 PaperInfo.tables 压缩成紧凑 Markdown 表格片段，让长论文里的关键表格直接进入智能体视野。"""
    if not tables:
        return ""
    parts: list[str] = []
    used = 0
    for tb in tables[:8]:
        rows = tb.get("rows") or []
        if len(rows) < 2:
            continue
        head = f"[Table Page {tb.get('page', '?')} #{tb.get('index', 1)}]"
        lines = [head]
        for r in rows[:8]:
            line = " | ".join(str(c) for c in r if str(c).strip())
            if line:
                lines.append("| " + line + " |")
        chunk = "\n".join(lines)
        if used + len(chunk) > max_chars:
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n\n".join(parts)


def _build_paper_excerpt(paper: PaperInfo, max_chars: int = 7500) -> str:
    """长论文「实验/方法/结果/表格页优先」智能采样：

    突破旧版“只截前 4500 字（前 3 页）”的局限：
      1. 固定保留第 1 页标题与摘要上下文（≤1100 字）；
      2. 对后续所有页按实验/方法/结果/表格/统计/物化指标密度打分，优先选出信息密度最高的页面并按页码顺序拼接；
      3. 追加 PyMuPDF 抽取出的结构化表格（`paper.tables`）紧凑预览，让 20–65 页长论文的核心表格直接进入智能体视野。
    """
    pages = list(paper.page_texts or [])
    if not pages:
        return "(无正文文本)"

    table_block = _format_table_previews(list(getattr(paper, "tables", None) or []), max_chars=1600)
    text_budget = max(2500, max_chars - (len(table_block) + 40 if table_block else 0))

    selected: list[tuple[int, str]] = []
    used = 0

    # 1) 固定保留第 1 页（摘要与研究设定）
    p1_no, p1_txt = pages[0]
    p1_chunk = f"[Page {p1_no}]\n{(p1_txt or '').strip()[:1100]}"
    selected.append((p1_no, p1_chunk))
    used += len(p1_chunk)

    # 2) 对其余页面按科学声明密度排序，高价值实验/结果/表格页优先入选
    scored: list[tuple[int, int, str]] = []
    for pno, txt in pages[1:]:
        body = (txt or "").strip()
        if not body:
            continue
        score = len(_SECTION_SCORE_RE.findall(body))
        # 轻度扣分参考文献页（避免把 References 选进采样）
        if re.match(r"(?i)^\s*(references|bibliography)\b", body[:120]):
            score = max(0, score - 15)
        scored.append((score, pno, body))

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen_rest: list[tuple[int, str]] = []
    for _sc, pno, body in scored:
        chunk = f"[Page {pno}]\n{body[:1350]}"
        if used + len(chunk) > text_budget:
            if text_budget - used >= 450:
                chosen_rest.append((pno, f"[Page {pno}]\n{body[:max(350, text_budget - used - 20)]}"))
                used = text_budget
            break
        chosen_rest.append((pno, chunk))
        used += len(chunk)

    chosen_rest.sort(key=lambda x: x[0])
    parts = [c for _, c in selected] + [c for _, c in chosen_rest]
    if table_block:
        parts.append("【结构化论文表格摘录】\n" + table_block)
    return "\n\n".join(parts) or "(无正文文本)"


def _build_code_excerpt(code: Optional[CodeInfo], config_graph: Optional[dict] = None) -> str:
    if code is None:
        return "(未提供代码包)"
    lines: list[str] = []
    for k, evs in list((code.params or {}).items())[:20]:
        if evs:
            e = evs[0]
            lines.append(f"- {k}: {e.raw_value} @ {e.location} | {e.snippet[:80]}")
    if config_graph and config_graph.get("resolved"):
        for k, evs in list(config_graph["resolved"].items())[:12]:
            if evs:
                e = evs[0]
                lines.append(f"- [config_graph] {k}: {e.raw_value} @ {e.location} | {e.snippet[:80]}")
    return "\n".join(lines) or "(代码仓未提取到静态配置)"


def _build_result_excerpt(user_results: Optional[dict], tabular: Optional[dict]) -> str:
    lines: list[str] = []
    if user_results:
        for k, v in list(user_results.items())[:15]:
            lines.append(f"- {k} = {v}")
    if tabular and tabular.get("columns"):
        for col, st in list(tabular["columns"].items())[:15]:
            lines.append(f"- [tabular] {col}: n={st['n']}, mean={st['mean']:.4g}, sd={st['sd']:.4g}")
    return "\n".join(lines) or "(未提供实测结果或数据表)"


def run_open_claim_audit(
    paper: PaperInfo,
    *,
    code: Optional[CodeInfo] = None,
    user_results: Optional[dict] = None,
    tabular: Optional[dict] = None,
    config_graph: Optional[dict] = None,
    active_packs: Optional[list[DomainPack]] = None,
    api_key: str = "",
    llm_base_url: str = "",
    llm_model: str = "",
    force_mock: bool = False,
    ask_fn: Optional[Callable[[str, str], Any]] = None,
) -> ClaimAuditBundle:
    """运行“AI 开放抽取 + L1-L3 程序化验真 + 有界反例自纠错”双轨主闭环。

    `ask_fn(stage, prompt)` 为离线测试注入点（stage 为 "extract" 或 "repair"），生产环境走 `llm.ask_json`。
    """
    packs = list(active_packs or [])
    pack_by_id = {p.id: p for p in packs}
    default_domain = packs[0].id if packs else "ml_simulation"

    def _call_llm(stage: str, prompt: str) -> Optional[dict]:
        if ask_fn is not None:
            try:
                res = ask_fn(stage, prompt)
                return res if isinstance(res, dict) else None
            except Exception:
                return None
        if force_mock or not str(api_key or "").strip():
            return None
        from .llm import ask_json
        obj, _note = ask_json(
            prompt, api_key, mode=f"open-claim-{stage}", max_tokens=1600,
            force_mock=force_mock, base_url=llm_base_url, model=llm_model,
        )
        return obj if isinstance(obj, dict) else None

    bundle = ClaimAuditBundle()
    if ask_fn is None and (force_mock or not str(api_key or "").strip()):
        bundle.source = "rule_fallback"
        bundle.stats = {
            "extracted": 0, "first_pass": 0, "repaired": 0,
            "repair_calls": 0, "blocked_loop": 0,
            "note": "未启用大模型或处于离线模式，开放声明抽取回落为确定性规则与 Domain Pack 校验",
        }
        return bundle

    paper_excerpt = _build_paper_excerpt(paper)
    extract_prompt = _EXTRACT_PROMPT.format(
        domains=", ".join(f"{p.id}({p.name})" for p in packs) or default_domain,
        guidance="\n".join(f"- [{p.name}] {p.claim_guidance()}" for p in packs) or "抽取关键实验声明与指标。",
        limit=MAX_OPEN_CLAIMS,
        paper_excerpt=paper_excerpt,
        code_excerpt=_build_code_excerpt(code, config_graph),
        result_excerpt=_build_result_excerpt(user_results, tabular),
    )

    raw_resp = _call_llm("extract", extract_prompt)
    raw_claims = (raw_resp or {}).get("claims") if isinstance(raw_resp, dict) else None
    if not isinstance(raw_claims, list):
        bundle.source = "rule_fallback"
        bundle.stats = {
            "extracted": 0, "first_pass": 0, "repaired": 0,
            "repair_calls": 0, "blocked_loop": 0,
            "note": "模型未返回合法 claims 列表，安全回落规则主轨",
        }
        return bundle

    bundle.source = "llm_verified"
    extracted = 0
    first_pass = 0
    repaired = 0
    repair_calls = 0
    blocked_loop = 0

    for idx, item in enumerate(raw_claims[:MAX_OPEN_CLAIMS], 1):
        claim = _parse_claim_dict(item, idx, default_domain)
        if claim is None:
            continue
        extracted += 1
        dpack = pack_by_id.get(claim.domain) or (packs[0] if packs else None)
        seen_sigs = {_claim_signature(claim)}

        ok, claim, diags = verify_claim(
            claim, paper=paper, code=code, tabular=tabular, domain_pack=dpack,
        )
        if ok:
            first_pass += 1
            if claim.is_semantic_clue:
                bundle.semantic_clues.append(claim)
            else:
                bundle.verified_claims.append(claim)
            continue

        # ---------------- 有界反例自纠错闭环 ----------------
        resolved = False
        for rno in range(1, MAX_REPAIR_ROUNDS + 1):
            if repair_calls >= MAX_TOTAL_REPAIR_CALLS:
                claim.repair_trace.append({"round": rno, "event": "budget_exhausted"})
                break
            repair_calls += 1
            repair_prompt = _REPAIR_PROMPT.format(
                claim_json=json.dumps(claim.to_dict(), ensure_ascii=False),
                diagnostics_json=json.dumps([d.to_dict() for d in diags], ensure_ascii=False),
                paper_excerpt=paper_excerpt[:3000],
            )
            rep = _call_llm("repair", repair_prompt)
            if not isinstance(rep, dict):
                claim.repair_trace.append({"round": rno, "event": "invalid_repair_response"})
                break
            action = str(rep.get("action") or "").strip().lower()
            if action == "drop":
                claim.repair_trace.append({
                    "round": rno, "event": "agent_dropped",
                    "reason": str(rep.get("reason") or "无法回原文证实"),
                })
                break
            if action != "update" or not isinstance(rep.get("claim"), dict):
                claim.repair_trace.append({"round": rno, "event": "unsupported_action", "action": action})
                break

            cand = _parse_claim_dict(rep["claim"], idx, claim.domain)
            if cand is None:
                claim.repair_trace.append({"round": rno, "event": "unparseable_candidate"})
                break
            cand.claim_id = claim.claim_id
            cand.repair_rounds = rno
            cand.repair_trace = list(claim.repair_trace)

            sig = _claim_signature(cand)
            if sig in seen_sigs:
                blocked_loop += 1
                claim.repair_trace.append({
                    "round": rno, "event": "loop_blocked",
                    "reason": "修复提案与历史尝试完全一致，熔断防空转",
                })
                break
            seen_sigs.add(sig)

            ok2, cand, diags2 = verify_claim(
                cand, paper=paper, code=code, tabular=tabular, domain_pack=dpack,
            )
            cand.repair_trace.append({
                "round": rno,
                "event": "verified_after_repair" if ok2 else "repair_failed",
                "diag_codes": [d.code for d in diags2],
            })
            claim = cand
            diags = diags2
            if ok2:
                repaired += 1
                resolved = True
                if claim.is_semantic_clue:
                    bundle.semantic_clues.append(claim)
                else:
                    bundle.verified_claims.append(claim)
                break

        if not resolved:
            claim.confidence = Confidence.INFERRED
            claim.verdict = ToleranceVerdict.INDETERMINATE
            bundle.unverified_claims.append(claim)

    bundle.stats = {
        "extracted": extracted,
        "first_pass": first_pass,
        "repaired": repaired,
        "repair_calls": repair_calls,
        "blocked_loop": blocked_loop,
    }
    return bundle
