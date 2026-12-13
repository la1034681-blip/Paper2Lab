"""V3 可插拔学科规则包协议（DomainPack）与注册表。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..models import ClaimType, CodeInfo, PaperInfo, Risk, ToleranceVerdict
from ..tolerance import ToleranceRule


class DomainPack(ABC):
    """学科规则包抽象基类。每个学科包独立声明探测逻辑、容差策略与 L2 确定性校验器。"""

    id: str = ""
    name: str = ""
    description: str = ""

    @abstractmethod
    def detect_score(self, paper_text: str, code_files: list[str]) -> float:
        """返回 [0.0, 1.0] 学科匹配度分数；支持跨学科论文同时激活多个包。"""

    @abstractmethod
    def claim_guidance(self) -> str:
        """向开放式声明抽取 Agent 注入的学科关注点提示。"""

    @abstractmethod
    def tolerance_rule(self, param_key: str, claim_type: ClaimType) -> ToleranceRule:
        """返回该学科下指定参数/声明类型的透明默认容差协议（Tier 3）。"""

    @abstractmethod
    def run_checks(
        self,
        paper: PaperInfo,
        code: Optional[CodeInfo] = None,
        tabular: Optional[dict] = None,
    ) -> list[dict]:
        """执行该学科的确定性 L2 校验，返回结构化检查项列表。"""

    def risk_profile(self, verdict: ToleranceVerdict, param_key: str = "") -> tuple[Risk, str]:
        """按 7 态柔性判定映射默认风险等级与理由（各学科包可按需覆写）。"""
        if verdict in (ToleranceVerdict.EXACT_MATCH, ToleranceVerdict.WITHIN_TOLERANCE,
                       ToleranceVerdict.STATISTICALLY_COMPATIBLE):
            return Risk.NONE, "在声明不确定度或学科合理容差内一致，不计风险扣分"
        if verdict == ToleranceVerdict.DIRECTIONAL_TREND_MATCH:
            return Risk.NONE, "绝对基线存在偏移但核心变化趋势/排序与论文结论一致"
        if verdict == ToleranceVerdict.CONDITIONAL_DEVIATION:
            return Risk.LOW, "存在客观实验环境/条件差异导致的可解释偏移，建议复核实验条件"
        if verdict == ToleranceVerdict.HARD_CONFLICT:
            return Risk.HIGH, f"[{self.name}] 超出合理容差带或违背确定性规则（{param_key or '核心声明'}）"
        return Risk.LOW, "缺少不确定度或对照证据，暂不作硬冲突判定"


class DomainRegistry:
    """全局学科规则包注册表。"""

    def __init__(self) -> None:
        self._packs: dict[str, DomainPack] = {}

    def register(self, pack: DomainPack) -> None:
        self._packs[pack.id] = pack

    def get(self, pack_id: str) -> Optional[DomainPack]:
        return self._packs.get(pack_id)

    def all_packs(self) -> list[DomainPack]:
        return list(self._packs.values())

    def detect(
        self,
        paper_text: str,
        code_files: Optional[list[str]] = None,
        *,
        threshold: float = 0.25,
        forced: Optional[list[str]] = None,
    ) -> tuple[list[DomainPack], dict[str, float]]:
        """自动探测并返回激活的学科规则包与得分表。"""
        files = list(code_files or [])
        scores: dict[str, float] = {}
        for pid, pack in self._packs.items():
            scores[pid] = round(max(0.0, min(1.0, float(pack.detect_score(paper_text, files)))), 3)

        if forced:
            active = [self._packs[pid] for pid in forced if pid in self._packs]
            return active, scores

        active = [
            self._packs[pid]
            for pid, sc in sorted(scores.items(), key=lambda kv: -kv[1])
            if sc >= threshold
        ]
        # 兜底：若都未达阈值，默认激活 ml_simulation（通用计算与仿真基线）
        if not active and "ml_simulation" in self._packs:
            active = [self._packs["ml_simulation"]]
        return active, scores
