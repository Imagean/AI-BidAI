## 改动概述

<!-- 一句话说明这次 PR 做了什么、为什么做 -->

## 变更类型

- [ ] `feat` 新功能
- [ ] `fix` 缺陷修复
- [ ] `perf` 性能优化
- [ ] `refactor` 重构（行为不变）
- [ ] `docs` 文档
- [ ] `test` 测试
- [ ] `chore` 构建/配置

## 影响模块

<!-- 例如 bid-app/app/services/drafts.py、web/src/views/workbench/Drafts.vue -->

## 验证结果

- [ ] `cd bid-app && python -m pytest -q` 通过
- [ ] 其余后端（`data-platform` / `eval-platform` / `model-gateway`）测试通过
- [ ] `cd web && npm run build` 通过
- [ ] 手动验证了核心交互（简述验证路径）

## 工程底线自查

- [ ] 涉及查询的代码已带 `owner_id` 归属过滤，且 fail-closed
- [ ] 没有让 AI 编造资质、业绩、报价或签章信息
- [ ] 并行代码没有跨线程共享 SQLAlchemy `Session`
- [ ] 未提交 `.env`、密钥、`data/real/`、上传文件或运行日志

## 相关 Issue

<!-- 例如 Closes #12 -->
