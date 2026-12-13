<div align="center">

# Paper2Lab V3.0

### 面向 AI4S 科研可复现性的「论文 — 代码 — 实验结果」跨学科双轨智能一致性审计平台

**An AI4S Cross-Disciplinary Reproducibility Auditing Agent for Papers, Code, and Experimental Results**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-6366F1)](https://github.com/langchain-ai/langgraph)
[![MCP](https://img.shields.io/badge/Protocol-MCP%20v1.5%20(15%20Tools)-0D9488)](serve_mcp.py)
[![InternLM](https://img.shields.io/badge/LLM-InternLM%20%2F%20OpenAI--Compatible-2563EB)](.env.example)
[![Tests](https://img.shields.io/badge/Regression-478%2F478%20PASS-10B981)](tests/)

[核心特性](#-核心特性) · [系统架构](#-系统架构) · [快速开始](#-快速开始) · [企业与双模部署](#-企业控制面与双模部署) · [MCP 与技能包](#-mcp-协议与-agent-skills) · [目录结构](#-工程目录结构)

</div>

---

## 📖 项目简介 | Overview

**Paper2Lab** 是一个面向科研可复现性（**AI for Science, AI4S**）的「论文 — 代码 — 实验结果」跨学科智能一致性审计平台。项目创新采用**「AI 智能体主导探索 × 确定性程序验真与兜底」**双轨架构，基于 **LangGraph** 编排框架模拟 **7 角色科研团队视野隔离协同**，并原生集成 **MCP（15 个科学工具）**、**Agent Skills 技能化封装**、**上下文工程与跨任务长周期记忆**，完整打通**「搜、读、算、做、写」**全链条与**「假设 — 实验 — 验证 — 迭代」**端到端科学闭环。

为突破传统“强数值精确比对”在跨学科场景下水土不服的瓶颈，Paper2Lab 引入 **7 态柔性科学容差体系**、**SI 国际量纲自动换算**、**零执行静态配置继承图**（AST + YAML/Hydra + Shell CLI）及 **三大可插拔学科规则包**（机器学习与仿真、化学与材料、生物医学 StatCheck 统计复算），同时提供统一商用主驾驶舱、安全沙箱、隐私路由网关与 SHA-256 防篡改电子审计账本，让每一份科学发现皆可验证、皆可复现。

> **English Summary:** Paper2Lab audits consistency and reproducibility across **Research Papers (PDF)**, **Code Repositories (ZIP)**, and **Experimental Results (JSON / CSV / TSV / XLSX)**. Combining an agentic LangGraph workflow (7 isolated scientific roles + persistent memory + 15 MCP tools) with deterministic L1–L3 programmatic verification, bounded counterexample self-correction, a 7-state scientific tolerance model, SI unit conversion, and enterprise compliance controls, Paper2Lab achieves **15/15 zero-crash validation** across real multi-disciplinary arXiv/GitHub/bioRxiv papers and **478/478 passing regression checks**.

---

## ✨ 核心特性

- **双轨智能体与有界自纠错**：AI 智能体主导开放式科研声明抽取、自主任务规划、观点对撞与证据答疑；确定性程序层执行 **L1（格式/物理合法性）→ L2（PDF 原文 BBox 锚点回填）→ L3（跨侧逻辑反例检测）** 三级验真，并驱动反例定向重写（上限 2 轮防死循环，离线无 Key 自动切换 `rule_fallback` 零崩溃兜底）。
- **「搜·读·算·做·写」全链条与四站 15 格闭环**：
  - **搜**：直连 6 大公开学术索引实时检索文献与引证核验（`literature.py` / `retrieval.py`）。
  - **读**：PyMuPDF 结构化表格还原 + 多模态图表解析（支持本地书生双模态 `Intern-S1-mini` 及云端 `Intern-S2` / `InternVL` 等）+ 化学分子式/CAS 对账 + CSV/TSV/XLSX（防 XXE）原始实验数据表解析。
  - **算**：4 件具名科学计算工具真算（FP16 下溢、有效批大小、统计重算等）+ SI 国际量纲换算 + StatCheck 独立复算 `t / F / χ² / r` 对应 p 值。
  - **做**：生成可证伪假设卡、仿真/复现实验方案与反事实有界迭代回边（全程不修改用户源码）。
  - **写**：输出结构化审计报告、根因追查、只读补丁草案、期刊审稿意见单及局部无闪烁「问一问」多轮证据问答。
- **突破纯数值精确比对（V3 跨学科引擎）**：
  - **7 态科学容差语义**：`EXACT_MATCH` · `WITHIN_TOLERANCE`（合理误差带内不扣分）· `CONDITION_DRIFT`（客观条件偏离单列）· `HARD_CONFLICT` · `UNVERIFIED_CLAIM` · `INDETERMINATE`（缺证据不扣分）· `NOT_APPLICABLE`。
  - **4 级容差继承**：审稿人覆写 > 论文原文 `± / SD / CI` > 参数/领域先验 > 学科默认基线。
  - **三大可插拔 Domain Packs**：`ml_simulation`（多 seed CV / FP16）、`chem_materials`（收率 `[0,100%]` / Kelvin 温标 / CAS）、`biomed_stats`（StatCheck 含下标 `F2,45` 复算与非法 `p>1` 拦截）。
  - **零执行静态配置图 + GB 级仓库流式安全解析**：静默展开 Python AST → YAML/Hydra → `.sh` CLI 覆盖链，对 500MB–1GB 级合法科研仓按后缀白名单安全流式读取（100% 硬拦截伪装 PDF / Zip Slip / Zip Bomb / XXE）。
- **统一商用主驾驶舱与企业级安全合规**：
  - 统一入口 [app.py](app.py)（`:8501`）：自动拉取 `/models` 下拉选型、兼容 `/anthropic` 路径、深色指挥台 + V3 容差标尺 + 商用审阅面板。
  - 无头企业控制面 [v4_platform/backend](v4_platform/backend)（`:8000`）：Starlette ASGI + OpenAPI 3.1 + SSE 实时流 + 多租户 RBAC + `strict_local` 物理禁公网路由 + HKDF 信封加密 + 阅后即焚物理擦除 + SHA-256 WORM 防篡改审计账本。

---

## 🏗 系统架构

```mermaid
flowchart TB
    subgraph L1["Layer 1 · 统一入口、协议接入与书生大模型基座"]
        UI["统一商用主驾驶舱 app.py (:8501)"]
        API["企业无头 API 控制面 (:8000 / SSE)"]
        MCP["MCP Server v1.5 (15 工具) + Agent Skills"]
        LLM["书生大模型 Intern-S1 / S2 / VL & OpenAI 兼容端点"]
    end

    subgraph L2A["轨道 A · AI 智能体主导层 (LangGraph)"]
        G1["四站 15 格闭环 (假设→实验→验证→迭代)"]
        G2["7 位置角色视野隔离 + 观点对撞"]
        G3["章节表格智能采样 + 长周期记忆"]
        G4["开放声明抽取 + 问一问证据答疑"]
    end

    subgraph L2B["轨道 B · 确定性程序验真与兜底层"]
        D1["L1–L3 三级验真 + BBox 锚点回填"]
        D2["7 态柔性科学容差 + SI 量纲引擎"]
        D3["零执行静态配置图 (AST/YAML/.sh)"]
        D4["4 件科学计算工具 + 离线 rule_fallback"]
    end

    subgraph L3["Layer 3 · 跨学科 Domain Packs & 企业安全合规底座"]
        P1["ML & 计算仿真包"]
        P2["化学与材料包"]
        P3["生物医学 StatCheck 包"]
        S1["Level 1/2 安全沙箱 · strict_local 隐私路由 · WORM SHA-256 账本"]
    end

    L1 --> L2A
    L1 --> L2B
    L2A -- "开放声明 / 假设" --> L2B
    L2B -. "反例回传重写 (≤ 2 轮熔断)" .-> L2A
    L2A --> L3
    L2B --> L3
```

---

## 🚀 快速开始

### 1. 环境准备
推荐使用 **Python 3.11 – 3.13**：

```bash
git clone https://github.com/LA1034681-BLIP/Paper2Lab.git
cd Paper2Lab
pip install -r requirements.txt
```

### 2. 配置大模型（可选，支持本地书生 / 云端 API / 离线零成本兜底）

```bash
# 复制环境变量模板（请勿将真实 .env 提交至 Git）
cp .env.example .env
```

支持三种灵活接入模式（三级优先级自动发现）：
1. **网页端即时填写（最高优先级）**：启动后在主驾驶舱「高级设置 · 模型 API」填入任意 OpenAI 兼容 Key 与 Base URL（如书生云端 `https://chat.intern-ai.org.cn/api/v1`），点击刷新即可自动拉取模型下拉列表。
2. **本机书生双模态本地模型（离线免费）**：在本地启动 OpenAI 兼容推理服务（如 `llama.cpp` + `Intern-S1-mini` 监听 `127.0.0.1:8080/v1`），即可离线启用文本推理与多模态读图。
3. **无 Key 离线确定性兜底**：不配置任何模型时，系统自动切换 `rule_fallback` 跑通解析、静态配置图、SI 量纲、Domain Pack 校验与科学计算，并如实标注未启用模型环节。

### 3. 启动统一商用主驾驶舱

```bash
python -m streamlit run app.py --server.port 8501
```

打开浏览器访问 `http://127.0.0.1:8501`，不上传文件也可直接点击 **「开始科研审计」** 体验内置受控演示全流程；上传自己的 `PDF`（必需）+ `ZIP`（可选）+ `JSON/CSV/TSV/XLSX`（可选）即可自动开始跨学科审计。

### 4. 命令行与演示包生成

```bash
# 生成标准演示与跨学科无代码 CSV 演示包
python tools/make_demo.py
python tools/make_crossdomain_demo.py

# 命令行无界面审计
python tools/run_audit_cli.py
```

---

## 🏢 企业控制面与双模部署

### 启动无头企业 API 控制面（期刊系统 / CI 集成）

```bash
python -m uvicorn v4_platform.backend.app.main:app --host 127.0.0.1 --port 8000
```

- OpenAPI 3.1 文档：`http://127.0.0.1:8000/openapi.json`
- 内置联调运维台：`http://127.0.0.1:8000/workbench`
- 健康检查与 WORM 哈希链自检：`GET /health`、`GET /api/v1/audit-ledger`

### 双模容器与云原生部署

```bash
# 模式 A：高校重点实验室 / 院所 / 药企内网断网私有化交付（启用 strict_local 物理禁公网）
docker compose -f v4_platform/deploy/docker-compose.private.yml up -d

# 模式 B：公有云多租户 SaaS Kubernetes 部署（含 HPA 自动扩缩容 + 沙箱零出网 NetworkPolicy）
kubectl apply -f v4_platform/deploy/k8s/saas-deployment.yaml
```

---

## 🔌 MCP 协议与 Agent Skills

### 启动 MCP Server v1.5（暴露 15 个科学工具）

```bash
# Streamable HTTP 模式（推荐用于远程 / 多客户端接入）
python serve_mcp.py --transport http --port 8791

# stdio 模式（接入 Claude Desktop / Cursor / Antigravity 等本地智能体）
python serve_mcp.py --transport stdio
```

### Agent Skills 技能包与 SciEvalKit 评测
- 自包含技能包位于 [skills/paper2lab-audit/SKILL.md](skills/paper2lab-audit/SKILL.md)，可通过 `python tools/pack_skill.py` 一键打包。
- 基准评测与书生·司南 **SciEvalKit** 契约对齐，详见 `paper2lab/evalsuite/scieval_compat.py` 与 `python tools/run_eval.py`。

---

## ✅ 实测验证与自动化回归

- **两轮 15 组真实多学科开源文献压测（15 / 15 零崩溃）**：覆盖 `microsoft/LoRA`（901 `.py` + 163 `.sh`）、`PatchTST`（411 `.sh` + 18 张表 + `.tsv`）、`Decision Transformer`（`.xlsx`）、`PINNs`（487 MB / 解压 1.07 GB 安全流式 19.7s 完检）、`rxn_yields`（790 MB 化学仓 11.9s 完检）、65 页 `MoleculeNet`、`BiFeO3` 固态材料、ACM 行为统计 `F(2,45)` StatCheck 复算等 10 余个学科领域。
- **10 大自动化回归与安全渗透套件（478 / 478 PASS）**：

```bash
python -B tests/verify_v3_crossdomain.py   # 37/37 量纲容差、Domain Pack、L1-L3 自纠错
python -B tests/verify_v3_ui.py            # 29/29 统一主驾驶舱与跨学科端到端
python -B tests/verify_v4_platform.py      # 26/26 企业 API、RBAC、恶意文件渗透拦截、SSE 与 WORM
python -B tests/verify_mcp.py              # 145/145 MCP stdio & HTTP 15 工具全量验证
python -B tests/verify_graph.py            # 65/65 LangGraph 四站状态机
python -B tests/verify_qa.py               # 75/75 多轮证据溯源与只读保证
```

- **推送前敏感密钥闸门**：

```bash
python -B tests/verify_no_secrets.py
```

---

## 📂 工程目录结构

```text
Paper2Lab/
├── app.py                        # 统一商用主驾驶舱入口（Streamlit, :8501）
├── serve_mcp.py                  # 标准 MCP Server v1.5 入口（stdio / Streamable HTTP）
├── .env.example                  # 环境变量配置样板（不含任何真实密钥）
├── .gitignore                    # 自动屏蔽密钥、缓存、运行期数据库与超大权重
├── requirements.txt              # 核心 Python 依赖清单
├── paper2lab/                    # 核心审计引擎（71 个零死代码生产模块）
│   ├── graph.py / pipeline.py / toolbox.py / planner.py / agent_roles.py / collider.py
│   ├── claim_agent.py / verifier.py / units.py / tolerance.py / config_graph.py / tabular_loader.py
│   ├── paper_parser.py / code_analyzer.py / vision.py / literature.py / chem.py / science_tools.py
│   ├── memory.py / loop.py / qa.py / qaui.py / llm.py / mcp_server.py
│   ├── deckui.py / v3ui.py / commercial_ui.py / models.py / selfcheck.py
│   ├── domains/                  # ml_simulation.py / chem_materials.py / biomed_stats.py
│   └── evalsuite/                # scieval_compat.py（书生·司南 SciEvalKit 评测契约对齐）
├── v4_platform/                  # 企业无头 API 控制面与双模部署清单
│   ├── backend/app/              # main / worker / auth / privacy_router / storage / sandbox / audit_log
│   └── deploy/                   # Dockerfile.backend / Dockerfile.sandbox / docker-compose.private.yml / k8s/
├── skills/paper2lab-audit/       # Agent Skills 自包含能力包
├── scripts/                      # 一键启动 / 停止脚本
├── tests/                        # 自动化回归、UI 与安全渗透验证套件
└── tools/                        # 10 个核心演示生成、CLI、评测与清理脚本
```

---

## 🛡 能力边界与安全声明

1. **只审计一致性，不编造数值**：不评价论文主观创新性、不替用户执行不可信训练代码、不反推论文未声明的参数；缺失证据一律如实标为 `INDETERMINATE` 且不扣就绪度总分。
2. **判定权与审阅权严格分层**：AI 归因解释、多轮答疑以及审稿人人工批注/容差覆写均独立记录于 SHA-256 防篡改账本，绝不静默篡改底层确定性程序结论。
3. **凭据安全**：本仓库仅提供 `.env.example` 与 `.streamlit/secrets.toml.example` 模板，`.gitignore` 已默认屏蔽所有真实密钥、运行期数据库与超大权重文件。
