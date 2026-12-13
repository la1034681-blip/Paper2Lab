# Paper2Lab V4 · 商用级前后端分离与双模合规平台底座

`v4_platform/` 复用了根目录 `paper2lab/` V3 跨学科审计引擎，提供面向 **公有云 SaaS（高校/期刊审稿）** 与 **内网私有化（科研院所/药企研发）** 的同构商用级工程实现。

## 一、核心工程架构
1. **后端控制面 (`backend/app/`)**：
   - `main.py`：Starlette ASGI 网关 + OpenAPI 3.1 + SSE (`text/event-stream`) 实时流式推送 + 零构建内置三栏工作台 (`/workbench`)。
   - `worker.py`：SQLite 持久化异步任务队列 + 阶段 Checkpoint 断点续跑 + 任务取消 + 审稿人人工批注与自定义容差覆写重算 + 期刊审稿意见单导出。
   - `auth.py`：多租户 RBAC（`admin / reviewer / researcher / viewer`）与硬跨租户隔离。
   - `privacy_router.py`：模型隐私路由网关——`strict_local` 策略物理阻断任何公网 LLM 端点调用，强制锁定内网私有模型（如书生 `Intern-S1-mini` / vLLM）。
   - `storage.py`：租户独立 HKDF-SHA256 派生密钥 + 认证信封加密落盘 + 未发表稿件“零留存 / 阅后即焚”物理覆写清零擦除。
   - `sandbox.py`：Level 1 文件安全闸门（拦截 Zip Slip / Zip Bomb / 伪装 PDF / XLSX XXE 注入 + 清空凭据的隔离解析子进程）与 Level 2 无网只读容器/gVisor 沙箱规格器。
   - `audit_log.py`：Append-Only + SHA-256 哈希链防篡改电子审计追踪账本（`verify_chain()` 全链验真）。
2. **统一商用交互界面**：
   - 用户端主驾驶舱统一收束至根目录 `app.py`（Streamlit，端口 `8501`）；后端控制面内置零构建 `/workbench` 页面用于快速联调与企业运维检查。
3. **双模部署清单 (`deploy/`)**：
   - 私有化一体编排：`deploy/docker-compose.private.yml`（内部断网模式 + PostgreSQL + MinIO）。
   - SaaS 云端部署：`deploy/k8s/saas-deployment.yaml`（HPA 自动扩缩容 + 沙箱零出网 `NetworkPolicy`）。

## 二、本机零构建快速启动
```powershell
# 启动 V4 商用控制面（端口 8000）
python -m uvicorn v4_platform.backend.app.main:app --host 127.0.0.1 --port 8000
```
打开浏览器访问 `http://127.0.0.1:8000/workbench` 即可直接体验三栏联动审阅台；访问 `http://127.0.0.1:8000/openapi.json` 查看完整接口契约。
内置联调 API Key（`X-API-Key`）：
- `p2l-saas-demo-key`：SaaS 期刊审稿租户（`ephemeral` 审完即焚）
- `p2l-private-inst-key`：院所私有化租户（`strict_local` 物理禁出公网）
- `p2l-viewer-demo-key`：只读观察员（无提交与批注权限）
