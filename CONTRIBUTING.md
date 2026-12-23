# 贡献指南 · 智标 BidAI

感谢你愿意为这个项目添砖加瓦！这是一套覆盖「商机发现 → 投标决策 → 标书编制 → 递交前检查」的 AI 招投标平台。无论你是修一个 Bug、补一条评测规则，还是改进文档，都欢迎提 Issue 或 Pull Request。

## 目录速览

| 路径 | 职责 |
|---|---|
| `bid-app/` | 主应用：招标项目、要求抽取、符合性自查、标书编制、材料管道、RAG、Agent |
| `data-platform/` | 公告采集与数据清洗 |
| `eval-platform/` | 评测指标与标注管理 |
| `model-gateway/` | 模型路由、Embedding 与本地/远程降级 |
| `web/` | Vue 3 + Vite + Element Plus 前端 |
| `scripts/` | 一键启动、评测脚本、数据分析工具 |
| `docs/` | PRD、架构设计、数据库设计、评测报告 |
| `data/eval/` | 公开招标来源的评测样例（可公开） |

## 环境准备

- **Python 3.12**（依赖按各服务 `requirements.txt` 安装；CI 使用 `requirements-ci.txt`）
- **Node.js 20+**（前端 `npm ci`）
- **Windows 双击启动**：运行根目录 `一键启动.bat`（纯 ASCII 菜单 + CRLF，内含英文选项）
- **命令行启动**：`python scripts/start_all.py`（支持 `--status` / `--stop` / `--restart` / `--with-llm`）

本地配置：

```bash
cp .env.example .env
# 编辑 .env，至少覆盖 JWT_SECRET 与 SEED_ADMIN_PASSWORD（≥ 32 位随机串）
```

> 生产模式（`APP_ENV=prod`）会拒绝弱密码并阻止启动，这是刻意设计的 fail-closed 保护。

## 开发流程

1. Fork 仓库并从 `master` 建分支，例如 `feat/xxx`、`fix/xxx`、`docs/xxx`。
2. 完成改动后，**必须跑通测试与构建**：

```bash
# 四个后端全量测试
cd bid-app && python -m pytest -q
cd ../data-platform && python -m pytest -q
cd ../eval-platform && python -m pytest -q
cd ../model-gateway && python -m pytest -q

# 前端生产构建
cd ../web && npm ci && npm run build
```

当前基线：bid-app 227 passed / 1 skipped，其余三服务共 51 passed，前端构建通过。GitHub Actions 的 `ci.yml` 会在每次 PR 上自动执行同一套检查。

3. 提交信息采用约定式前缀，与仓库历史保持一致：
   - `feat:` 新功能
   - `fix:` 缺陷修复
   - `perf:` 性能优化
   - `refactor:` 重构（行为不变）
   - `docs:` 文档
   - `test:` 测试
   - `chore:` 构建/配置/依赖

4. 提 PR 时填写模板，说明改动动机、验证结果和影响范围。

## 几条不能破的工程底线

这些规则来自项目的架构决策与多轮代码审查，改动相关代码时请务必遵守：

- **归属隔离 fail-closed**：所有业务查询必须带 `owner_id` 过滤；向量库集合全局共享，RAG 命中后必须回查资产归属，禁止跨用户复用。
- **AI 不编造**：标书正文不得虚构资质、业绩、证书或签章；缺失信息用 `【待填:xxx】` 结构化占位，签发前由 readiness 硬闸门拦截。
- **人工确认后才入正文**：材料管道中，导入文件只生成候选绑定，经人工 `confirmed` 后才写入标书正文。
- **并发安全**：并行任务中不要跨线程共享 SQLAlchemy `Session`；先在主线程完成归属内数据预取，再在线程池做纯计算，回主线程顺序落库。
- **路径脱敏**：写进标书正文的材料说明不得包含本机绝对路径，统一使用「原件随本投标文件附件提供，请人工核对」。
- **降级可观测**：LLM / Embedding / OCR 不可用时静默降级到规则或本地模型，但不得改变业务语义或绕过校验。

## 安全与隐私（重要）

**请勿在 Issue、PR 或提交中包含：**

- `.env`、真实 `JWT_SECRET`、API Key、数据库密码、Token
- `data/real/`（真实招标原文与标注队列，含公告原始联系人信息，已被 `.gitignore` 排除且不在公开仓库中）
- `bid-app/storage/`、`bid-app/chroma_data/`、`logs/`、`*.db`、用户上传的招标文件与企业资料

如发现安全漏洞，请优先通过 GitHub 私有漏洞报告（Security → Report a vulnerability）联系维护者，不要公开细节。

## 许可证

提交贡献即表示同意你的代码以 [MIT License](LICENSE) 发布。
