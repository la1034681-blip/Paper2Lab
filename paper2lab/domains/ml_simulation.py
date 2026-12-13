"""学科规则包 1：AI 与计算仿真（ml_simulation）。

职责：
  - 继承并统合既有 ML/DL 超参、数值仿真参数与 `scifuncs.py` 浮点精度/统计工具；
  - 对配置类超参保持严格精确比对（rel_tol=0），对随机实验指标提供合理随机性容差带；
  - 内置 L2 确定性校验：FP16 精度下溢隐患检测、实验结果多轮随机波动检测。
"""
from __future__ import annotations

import re
from typing import Optional

from ..models import ClaimType, CodeInfo, PaperInfo, ToleranceVerdict
from ..scifuncs import run as run_sci_tool
from ..tolerance import ToleranceRule
from .base import DomainPack

_ML_HINT = re.compile(
    r"(?i)\b(learning\s*rate|batch\s*size|epoch|optimizer|adamw?|sgd|transformer|"
    r"neural\s+network|backprop|dropout|dataset|accuracy|f1[\s\-]?score|loss|"
    r"monte\s*carlo|finite\s+element|simulation|pde|ode|mesh|solver|benchmark)\b|"
    r"学习率|批大小|训练轮数|神经网络|优化器|数值仿真|蒙特卡洛|有限元"
)
_FP16_CODE_HINT = re.compile(r"(?i)\b(fp16|float16|half\(\)|autocast|GradScaler|amp)\b")
_STRICT_CONFIG_KEYS = {
    "learning_rate", "batch_size", "epochs", "iterations", "seed",
    "dropout", "weight_decay", "momentum", "warmup", "input_size", "num_clusters",
}


class MLSimulationPack(DomainPack):
    id = "ml_simulation"
    name = "AI 与计算仿真"
    description = "覆盖机器学习超参、数值仿真边界/步长配置、FP16 精度下溢与多随机种子指标波动核验"

    def detect_score(self, paper_text: str, code_files: list[str]) -> float:
        hits = len(_ML_HINT.findall(paper_text or ""))
        code_bonus = 0.25 if any(
            f.lower().endswith((".py", ".ipynb", ".cu", ".m", ".jl", ".yaml", ".yml"))
            for f in (code_files or [])
        ) else 0.0
        text_score = min(0.75, hits * 0.08)
        return min(1.0, text_score + code_bonus)

    def claim_guidance(self) -> str:
        return (
            "重点抽取：模型架构/超参（learning_rate, batch_size, optimizer, scheduler, seed）、"
            "数值仿真步长/边界条件/精度模式（fp16/bf16/fp32）、带 ±SD 的多次运行主指标与硬件条件。"
        )

    def tolerance_rule(self, param_key: str, claim_type: ClaimType) -> ToleranceRule:
        key = (param_key or "").lower()
        # 静态超参配置要求严格精确一致（不给宽松放水）
        if claim_type == ClaimType.EXACT_PARAM or key in _STRICT_CONFIG_KEYS:
            return ToleranceRule(
                rel_tol=0.0, abs_tol=0.0, sigma_mult=2.0,
                max_conditional_rel=0.05, source="ml_simulation:strict_config",
            )
        # 实测结果指标（受随机种子、GPU 非确定性算子影响，默认给 1.5% 相对容差，若论文有 ±SD 则由 Tier 1 覆盖）
        return ToleranceRule(
            rel_tol=0.015, abs_tol=0.0, sigma_mult=2.0,
            max_conditional_rel=0.15, source="ml_simulation:metric_stochasticity",
        )

    def run_checks(
        self,
        paper: PaperInfo,
        code: Optional[CodeInfo] = None,
        tabular: Optional[dict] = None,
    ) -> list[dict]:
        checks: list[dict] = []
        # 1) FP16 下溢检查：检查论文声明的极小学习率/epsilon 在 fp16 下是否直接落成 0
        has_fp16_hint = False
        if paper.page_texts:
            full_text = "\n".join(t for _, t in paper.page_texts)
            has_fp16_hint = bool(_FP16_CODE_HINT.search(full_text))
        if code and code.params:
            for evs in code.params.values():
                if any(_FP16_CODE_HINT.search(ev.snippet or "") for ev in evs):
                    has_fp16_hint = True
                    break

        if has_fp16_hint and "learning_rate" in (paper.params or {}):
            lr_ev = paper.params["learning_rate"]
            res = run_sci_tool("fp16_precision", {"raw": lr_ev.raw_value, "precision": "fp16"})
            if res.get("ok"):
                dropped = (res.get("value") == 0.0 and lr_ev.normalized not in (0, 0.0, None))
                checks.append({
                    "pack": self.id,
                    "check_id": "ml_fp16_underflow",
                    "title": "FP16 浮点精度下溢检查（Learning Rate）",
                    "verdict": (ToleranceVerdict.HARD_CONFLICT.value if dropped
                                else ToleranceVerdict.EXACT_MATCH.value),
                    "reason": res.get("text", ""),
                    "location": lr_ev.location,
                    "snippet": lr_ev.snippet,
                    "metrics": {"raw": lr_ev.raw_value, "fp16_actual": res.get("value")},
                })

        # 2) 若提供了多轮实验数据表，报告各指标的跨轮次离散度（CV%），跳过轮次编号/种子列
        _ID_COLS = {"seed", "run", "run_id", "trial", "epoch", "step", "fold", "id", "index", "idx", "sample_id"}
        if tabular and tabular.get("columns"):
            for col, st in list(tabular["columns"].items())[:8]:
                if (col or "").strip().lower() in _ID_COLS:
                    continue
                if st.get("n", 0) >= 2:
                    mean = st["mean"]
                    sd = st["sd"]
                    cv = abs(sd / mean) if abs(mean) > 1e-12 else 0.0
                    checks.append({
                        "pack": self.id,
                        "check_id": f"ml_multi_run_{col}",
                        "title": f"多轮实验离散度统计（{col}）",
                        "verdict": (ToleranceVerdict.CONDITIONAL_DEVIATION.value if cv > 0.10
                                    else ToleranceVerdict.STATISTICALLY_COMPATIBLE.value),
                        "reason": (f"共 {st['n']} 次实测：均值 {mean:.4g} ± SD {sd:.4g}（CV={cv:.1%}），"
                                   f"95% CI [{st['ci95'][0]:.4g}, {st['ci95'][1]:.4g}]"),
                        "location": tabular.get("source", "tabular"),
                        "snippet": f"{col}: n={st['n']}, mean={mean:.4g}, sd={sd:.4g}",
                        "metrics": st,
                    })
        return checks
