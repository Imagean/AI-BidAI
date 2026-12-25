# 智标 BidAI - AI 招投标智能助手

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/Imagean/AI-BidAI/actions/workflows/ci.yml/badge.svg)](https://github.com/Imagean/AI-BidAI/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Vue 3](https://img.shields.io/badge/vue-3-42b883.svg)](https://vuejs.org/)

覆盖「商机发现 → 投标决策 → 标书编制 → 递交前检查」全链路的 AI 招投标平台。项目定位为企业级交付标准 + 开源可复现实践，包含 4 个后端服务、1 个前端应用和完整的异步任务 / 评测 / 部署体系。

![智标 BidAI 工作台首页](docs/images/home.png)

- 需求文档：[PRD.md](PRD.md)
- 数据库设计：[docs/05-数据库设计.md](docs/05-数据库设计.md)
- 架构设计：[docs/06-架构设计.md](docs/06-架构设计.md)
- 评测报告：[docs/02-评测报告.md](docs/02-评测报告.md)
- 性能测试报告：[docs/07-性能测试报告.md](docs/07-性能测试报告.md)
- 微调报告：[docs/08-微调报告.md](docs/08-微调报告.md)
- 真实数据重训报告：[docs/11-真实数据重训报告.md](docs/11-真实数据重训报告.md)
- 真实评测报告：[docs/10-真实评测报告.md](docs/10-真实评测报告.md)
- 480 条真实评测报告：[docs/12-480条真实评测报告.md](docs/12-480条真实评测报告.md)
- v6 交叉验证报告：[docs/13-v6交叉验证报告.md](docs/13-v6交叉验证报告.md)
- 本地模型接入与 A/B：[docs/14-本地模型接入与A-B报告.md](docs/14-本地模型接入与A-B报告.md)
- 真实标注指南：[docs/09-标注指南.md](docs/09-标注指南.md)
- 领域速成：[docs/01-领域速成-招投标.md](docs/01-领域速成-招投标.md)

---

## 1. 功能概览

| 模块 | 能力 | 主要实现 |
|---|---|---|
| F1 商机雷达 | 公告批量导入、AI 匹配评分、状态流转、投标日历 | `announcements` / `calendar` |
| F2 项目快评 | 门槛清单、风险等级与可解释的 AI 投/不投建议（建议投 / 谨慎 / 不建议） | `bidding` 项目快评 |
| F3 文件解析 | PDF/Word 上传、章节树、切片入库、质量报告 | PyMuPDF / python-docx |
| F4 要求抽取 | 六维要求结构化、★条款识别、冲突检测 | 规则 + LLM 双通道 |
| F5 企业资料库 | 资质 / 业绩 / 财务 / 人员证书、到期预警、OCR | `company` |
| F6 符合性自查 | LangGraph 并行核验、四分类判定、双侧证据校验、人工裁决与签发 interrupt、版本化报告 | `graph/check_pipeline.py` |
| F7 评分测算 | 客观分规则引擎（业绩/证书/人员/财务指标）+ 主观分 LLM 预估、失分点清单 | `scoring` |
| F8 废标风险清单 | 形式要求自动生成检查项、人工确认单 | `checklist` |
| F9 应答草稿 | 点对点应答、模板库、微调文风对比 | `drafts` |
| F10 历史标书资产 | 资产入库、向量检索、中标率看板 | `assets` / Chroma |
| F11 标书组装 | Word 自动目录与章节编号、分页预览、版本对比、签发固化 | python-docx |
| F12 法规知识库 | 法规导入（仅管理员）、RAG 检索、合规问答与法条引用 | `laws` |
| F13 竞对分析 | 中标记录、报价区间、竞争态势摘要 | `competitors` |
| F14 Agent 助手 | 有界 ReAct（工具选择→调用→观察，≤3 轮）+ 意图路由兜底、链路可视化 | MCP + 工具注册表 |
| F15 项目看板 | 项目阶段看板、任务自动生成与自动完成（人工调整优先）、通知中心 | `projects` / `tasks` |
| F16 配置中心 | ★规则、判定口径、风险规则、模板库 | `ConfigCenter` |
| F17 数据中台 | 采集、清洗、处理、治理独立服务 | `data-platform` |
| F18 评测中台 | 抽取 / 判定 / 问答 / Agent / 性能评测 | `eval-platform` |
| F19 系统管理 | 用户角色、审计日志、模型路由、异步任务队列 | `admin/*` |

---

## 2. 系统架构

```mermaid
flowchart LR
    U[浏览器 Vue3] -->|/api| A[bid-app :8001]
    A -->|解析/抽取请求| D[data-platform :8002]
    A -->|评测上报| E[eval-platform :8003]
    A -->|LLM 调用| G[model-gateway :8004]
    A --> DB[(MySQL / SQLite)]
    A --> R[(Redis)]
    A --> C[(Chroma 向量库)]
    W[bid-worker x N] --> DB
    W --> A
    D --> DB
    E --> DB
    G --> LLM[外部 LLM API / 本地 Qwen]
```

| 服务 | 端口 | 职责 |
|---|---|---|
| `bid-app` | 8001 | 主业务 API：项目、解析、抽取、自查、草稿、资产、法规、用户、异步队列 |
| `data-platform` | 8002 | 数据采集（政采网 / 公共资源交易中心）、清洗、处理、治理 |
| `eval-platform` | 8003 | 评测数据集、指标计算、模型对比、真实评测标注 |
| `model-gateway` | 8004 | 模型路由、API ↔ 本地微调模型切换、Token 统计 |
| `bid-worker` | - | 数据库队列消费者，可水平扩容 |
| `web` | 5173 / 8080 | Vue3 + Element Plus 前端（开发 5173，容器 8080） |

技术栈：FastAPI、SQLAlchemy 2、Alembic、LangGraph、Chroma、MCP、Vue3、Element Plus、Vite、MySQL/SQLite、Redis、Docker Compose。

---

## 3. 目录结构

```text
AI招投标助手/
├── bid-app/            # 主业务服务（app/、tests/、migrations/、alembic.ini）
├── data-platform/      # 数据中台（爬虫、清洗、治理）
├── eval-platform/      # 评测中台
├── model-gateway/      # 模型网关
├── web/                # Vue3 前端
├── deploy/             # docker-compose 与 MySQL 初始化
├── scripts/            # 数据构建、评测、模型对比脚本
├── docs/               # 领域、评测、技术亮点、对比分析
├── training/           # 微调与训练产物（不入库）
├── PRD.md
└── .env.example
```

---

## 4. 本地快速开始

环境要求：Python 3.12、Node.js 20+；LLM / Chroma 均为可选，缺失时自动降级到规则引擎与 HashEmbedding。

### 4.1 安装依赖

```powershell
# 四个后端服务
pip install -r bid-app/requirements.txt
pip install -r data-platform/requirements.txt
pip install -r eval-platform/requirements.txt
pip install -r model-gateway/requirements.txt

# 前端
cd web; npm install; cd ..
```

> Windows 上如需 OCR / Embedding，首次运行会下载 EasyOCR 与 sentence-transformers 模型；仅跑测试可使用 `bid-app/requirements-ci.txt`。

### 4.2 启动服务（各开一个终端）

```powershell
cd bid-app;        python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
cd data-platform;  python -m uvicorn app.main:app --host 127.0.0.1 --port 8002
cd eval-platform;  python -m uvicorn app.main:app --host 127.0.0.1 --port 8003
cd model-gateway;  python -m uvicorn app.main:app --host 127.0.0.1 --port 8004
cd bid-app;        python -m app.worker          # 异步任务 worker（可启动多个）
cd web;            npm run dev                   # http://localhost:5173
```

- 首次启动自动建表 / 执行 Alembic 迁移，并创建默认管理员 `admin / admin123`（生产环境必须修改）。
- 健康检查：`GET http://127.0.0.1:8001/health`。
- 接口文档：`http://127.0.0.1:8001/docs`。

### 4.3 一键启动

**Windows 最简单：双击项目根目录的 `一键启动.bat`**，菜单选 1 启动 / 2 状态 / 3 停止 / 4 重启。
也可带参数直接执行：`一键启动.bat status`、`一键启动.bat stop`、`一键启动.bat restart`。

命令行方式（Python 脚本，功能等价）：

```powershell
python scripts/start_all.py              # 后台启动全部服务
python scripts/start_all.py --no-worker  # 不启动异步 worker
python scripts/start_all.py --with-llm   # 连本地微调模型一起起（吃约 5GB 显存，默认不开）
python scripts/start_all.py --status     # 查看各服务状态
python scripts/start_all.py --stop       # 停止全部服务
python scripts/start_all.py --restart    # 先停后起
```

- 默认启动 6 个服务：bid-app(8001)、data-platform(8002)、eval-platform(8003)、model-gateway(8004)、worker、web(5173)
- 自动跳过已占用端口，日志写入 `logs/`，PID 记录在 `.run/pids.json`；`--stop` 会同时清理 PID 记录失配的残留进程
- Python 解释器优先用 `C:\ProgramData\anaconda3\python.exe`（项目依赖装于此），可用 `PYTHON` 环境变量覆盖；npm 自动解析 `npm.cmd`
- 启动后访问 `http://localhost:5173`

### 4.4 可选外部依赖

```powershell
# 本地 Chroma（不启动则 RAG 自动降级）
chroma run --path ./bid-app/chroma_data
# Redis 仅预留给后续 Celery，可暂不启动
# CCGP 出口 IP 被频控时，可为 data-platform 配置代理
$env:CRAWLER_PROXY = "http://127.0.0.1:7890"
```

### 4.5 初始化演示数据（可选）

```powershell
# 企业基本信息 / 人员证书 / 企业材料
python scripts/seed_demo_company.py
# 将 data/real/tender_texts 中的真实招标文本重建为 DOCX 并导入（默认导入全部并解析）
python scripts/import_real_tenders.py
# 采集 CCGP 公开中标公告，写入竞对分析（需可访问外网）
python scripts/collect_award_records.py --pages 2 --limit 20
```

---

## 5. 异步任务队列与多 worker

队列基于数据库表 `task_job`，不依赖消息中间件：

- **原子领取**：带条件的 `UPDATE`，同一任务只会被一个 worker 执行。
- **失败重试**：指数退避（`5s × attempts`），超过 `max_attempts` 置为 failed。
- **僵尸回收**：worker 启动时及每 60 秒回收 `running` 超过 10 分钟的任务。
- **任务类型**：`check_run`、`file_parse`、`requirement_extract`、`draft_generate`。
- **进度持久化**：`check_progress` 表按项目唯一，支持多 worker 并行累加不丢更新。
- **管理页面**：系统管理 → 任务队列（`/admin/jobs`），支持统计、筛选、取消、重试、详情。

常用接口（队列管理接口仅管理员；任务详情管理员或该任务归属人可查）：

```text
POST /api/jobs                     入队（管理员）
GET  /api/jobs?status=&task_type=  列表（管理员）
GET  /api/jobs/stats               队列统计（管理员）
GET  /api/jobs/{id}                详情（管理员或任务归属人）
POST /api/jobs/{id}/cancel         取消（管理员）
POST /api/jobs/{id}/retry          重试（管理员）
POST /api/files/{id}/parse-async           异步解析
POST /api/files/{id}/extract-async         异步抽取
POST /api/projects/{id}/check/run-async    异步自查
POST /api/projects/{id}/drafts/generate-async  异步草稿
```

---

## 6. 测试

```powershell
cd bid-app;        python -m pytest -q      # 197 项（含 1 项可选 MySQL 集成测试，未设 TEST_MYSQL_URL 时跳过）
cd data-platform;  python -m pytest -q      # 17 项
cd eval-platform;  python -m pytest -q      # 18 项
cd model-gateway;  python -m pytest -q      # 16 项
cd web;            npm run build
```

测试使用内存 SQLite 与 HashEmbedding，不调用真实 LLM；CI 配置见 [.github/workflows/ci.yml](.github/workflows/ci.yml)。

---

## 7. Docker 部署

```powershell
cd deploy
Copy-Item ..\.env.example .env
# 编辑 deploy/.env，必填：
#   JWT_SECRET（至少 32 位随机串）
#   SEED_ADMIN_PASSWORD（至少 8 位，非 admin123）
#   MYSQL_ROOT_PASSWORD

docker compose up -d --build
docker compose up -d --scale bid-worker=3    # 按需扩容 worker
```

| 入口 | 地址 |
|---|---|
| 前端 | http://localhost:8080 |
| 主 API | http://localhost:8001 |
| MySQL | localhost:3306 |
| Chroma | localhost:8000 |
| n8n | http://localhost:5678 |

`APP_ENV=prod` 时启动会校验安全配置：JWT 弱密钥、默认管理员密码、CORS `*` 任一命中都会拒绝启动。

---

## 8. 数据库迁移

首版迁移为 `migrations/versions/463ff182aeb6_initial_schema.py`（初版 39 张表，`check_report` 由 `8f2c1a7d9b44` 新增，后续迁移叠加至 40 张业务表，迁移链至 `n0a1b2c3d4e5`）；服务启动时自动 `upgrade head`；已有业务表但无 `alembic_version` 的旧库会先经 `ensure_legacy_schema` 幂等补齐缺表/缺列/唯一约束并回填任务归属，再 `stamp head` 建立基线。迁移公共去重/解析/回填辅助位于 `bid-app/bid_shared/`（无 `app.*` 依赖的共享包，Alembic 脚本、`schema_sync` 与应用归属解析共用同一实现）。

```powershell
cd bid-app
alembic revision --autogenerate -m "描述本次变更"
alembic upgrade head
alembic downgrade -1
```

---

## 9. 主要环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./bid.db` | 本地 SQLite（相对路径按 `bid-app` 根解析）；容器内为 MySQL |
| `JWT_SECRET` | `dev-secret-change-me` | 生产必须覆盖，长度 ≥ 32 |
| `SEED_ADMIN_USER` / `SEED_ADMIN_PASSWORD` | `admin` / `admin123` | 仅首次启动创建 |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 逗号分隔，生产禁止 `*` |
| `LLM_API_KEY` | 空 | 为空时走规则引擎 |
| `LLM_GATEWAY_URL` | `http://127.0.0.1:8004/llm/chat` | 模型网关地址 |
| `GATEWAY_API_KEY` | 空 | model-gateway 服务级鉴权；非空时业务接口需 `X-API-Key`（bid-app 自动携带） |
| `EVAL_API_KEY` | 空 | eval-platform 服务级鉴权；非空时业务接口需 `X-API-Key` |
| `CHROMA_URL` / `CHROMA_PATH` | 空 / `./chroma_data` | 向量库 HTTP 或本地目录；相对路径按 `bid-app` 根解析，`:ephemeral:` 为内存模式 |
| `STORAGE_DIR` | `./storage` | 上传文件存储目录；相对路径按 `bid-app` 根解析，与进程 CWD 解耦 |
| `MCP_OWNER_ID` | 空 | MCP stdio 工具服务端归属；配置后优先于客户端 `owner_id` 参数，缺失且未传 `owner_id` 时拒绝调用 |
| `EMBEDDING_GATEWAY_URL` | `http://127.0.0.1:8004/embeddings` | 统一 Embedding 入口（网关本地 bge 模型）；失败时回退本地 |
| `EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 本地兜底模型；为空时使用 HashEmbedding |
| `RERANK_MODEL` | 空 | 可选 CrossEncoder 重排（如 `BAAI/bge-reranker-base`） |
| `N8N_WEBHOOK_URL` | 空 | 自动化事件推送 |

---

## 10. 已知限制与后续规划

- RAG 向量化统一由 model-gateway `/embeddings` 提供（本地 `bge-small-zh`），网关不可用时回退本地模型 + HashEmbedding 保底；支持通过 `RERANK_MODEL` 开启 bge-reranker 重排（默认关闭）。
- Agent 为有界 ReAct（最多 3 轮工具调用），复杂多步规划能力仍有限，LLM 不可用时自动回退意图路由。
- Redis / Celery 依赖已预留，当前队列使用数据库实现，便于单机演示与多 worker 水平扩容。
- 扫描件 OCR、Embedding 模型首次运行需联网下载。
- 评测标注数据为公开招投标数据构建，评测结论见 [docs/02-评测报告.md](docs/02-评测报告.md)。

---

## 11. 开源许可与数据说明

- **许可证**：[MIT License](LICENSE)，允许自由使用、修改、商用与再分发，请保留版权声明。
- **安全提示**：仓库内 `.env.example` 仅为配置模板；`config.py` 中的默认管理员密码仅用于本地开发演示。部署到任何非本机环境前，务必通过环境变量覆盖 `JWT_SECRET` 与 `SEED_ADMIN_PASSWORD`（服务在 `prod` 模式下会拒绝弱密码并阻止启动）。请勿将填好密钥的 `.env` 提交到仓库。
- **数据来源**：`data/eval/` 中的评测样本整理自中国政府采购网等公开招标公告，仅用于算法评测与学术研究。含公告原始联系人信息的 `data/real/`（真实招标原文与标注队列）不随仓库公开，可在本地用 `scripts/extract_real_tender_texts.py` 与 `scripts/build_tender_requirements.py` 自行重建；评测结论见 [docs/02-评测报告.md](docs/02-评测报告.md)。
- **免责声明**：本工具生成的标书草稿、符合性自查与评分测算仅供参考，正式投标前须由人工复核，AI 不替用户编造资质、业绩或签章信息。
- **参与贡献**：欢迎通过 Issue 模板（缺陷报告 / 功能建议）反馈，或提交 PR，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 12. Agent Skill：无界面一步到位生成标书

仓库内置 [`skills/bidai-agent`](skills/bidai-agent)，让任意 AI Agent 通过 REST API 直接调用 BidAI，**无需打开网页**即可完成从招标文件到可签发标书的全流程。纯 Python 标准库实现，零额外依赖。

```bash
# 先启动服务
python scripts/start_all.py

# 一条命令跑完：登录 → 建项目 → 上传 → 解析 → 抽取 → 自查 → 草稿 → 闸门 → 签发 → 导出
python skills/bidai-agent/scripts/bidai_client.py run \
  --tender "/path/to/招标文件.pdf" \
  --project-name "某某项目投标文件" \
  --out-dir "./bidai_out"
```

产出：签发版 `.docx`、含已确认材料原件的 `.zip` 附件包，以及机器可读的 `result.json`。

- **安装方式**：将 `skills/bidai-agent` 复制到 `~/.workbuddy/skills/`（WorkBuddy 用户级技能），或安装打包好的 `bidai-agent.zip`。
- **安全边界**：Agent 不会编造报价/签章（以 `manual_todo` 清单交人工填写）；材料默认 `pending` 需人工确认；readiness `blocking` 硬拦截签发。
- 完整接口契约见 [skills/bidai-agent/references/api_reference.md](skills/bidai-agent/references/api_reference.md)。
