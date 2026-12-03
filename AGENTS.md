# design-ops-copilot 项目规则

Figma 设计稿提取、大模型 Function Calling 结构化审计与自动校验、飞书多维表格同步及 React 提效数据看板

> 全局协作约定与通用工作流已由 Antigravity 全局插件提供；本文件仅维护**本项目专属定位、入口、红线与验证命令**。

## 关键入口

- 需求与成功标准：`.project/BRIEF.md`
- 技术方案：`docs/技术方案.md`
- 跨会话交接：`.project/CURRENT.md`（仅在任务相符时沿此恢复）

## 项目专属约束

- **密钥隔离红线**：严禁将 `.env`、真实大模型 `API Key`、飞书 `App Secret` 或 `data/*.db` 纳入 Git 暂存与提交；公开仓库仅保留 `.env.example`。
- **真实/演示分离**：不得将本地 `DEMO` 规则回放或飞书 `Dry-Run` 预览标注为线上真联调结果。

### 类型红线（`software-app`）

- 优先现有工具与能力，确有交互或工程收益才新建应用；架构、根因与取舍由 Agent 主导。
- UI / 页面行为须以真实运行证据（Antigravity `browser`、模拟器或实际截图）验证，源码检查不等于视觉验收。
- 新增生产依赖、数据结构迁移、公开发布或付费服务须明确纳入批准范围。
- 验证优先覆盖受影响模块；全量构建仅在集成或发布候选点执行。

## 运行与验收命令

- **后端自动化测试**：`.venv/bin/pytest -v`
- **Figma 插件构建**：`cd figma-plugin && npm run build`（产出 `figma-plugin/dist/code.js`）
- **React 看板构建**：`cd frontend && npm run build`（Node v22–26 统一使用 `vite build --configLoader native`）
- **48 节点基准测试**：`.venv/bin/python scripts/run_live_benchmark.py --mode auto --sync-feishu`（未配 `.env` 时可加 `--mode demo --dry-run`）
- **一键本地启动**：`./start.sh`（监听 `http://127.0.0.1:8787`）
