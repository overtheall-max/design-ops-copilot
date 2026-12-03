# Design Ops Copilot

面向体验设计团队的 AI 全栈提效工作台：**Figma 插件设计稿提取 → 大模型 Function Calling 结构化审计与自动校验 → 飞书开放平台多维表格幂等同步 → React 提效数据看板**。

## 为什么做这个工具

在全球化软硬件产品的体验设计流程中，设计师完成 Figma 稿后，往往需要手工逐条复制文案到多维表格、核对术语与中英混排、检查按钮长度与报错恢复引导、再补充英文初译并统计走查进度。本项目将这条高重复人工链路工程化，做到**一键提取、自动结构化校验、幂等入表与耗时可观测**。

## 整体架构

```mermaid
flowchart LR
    FIG["Figma Desktop 插件<br/>(TypeScript / manifest v1)"] -->|"POST /api/runs/extract"| API["FastAPI 本地服务<br/>(127.0.0.1:8787)"]
    SAMPLE["内置 48 节点 UI 样本<br/>或导入 JSON"] --> API
    API --> LLM["OpenAI 兼容大模型 API<br/>Function Calling"]
    LLM --> VAL["Pydantic v2 Schema<br/>+ 确定性业务规则校验"]
    VAL -->|"校验失败回传精确错误<br/>定向修复重试 (≤2次)"| LLM
    VAL --> DB["SQLite 持久化与指标统计"]
    DB -->|"node_key 幂等 Upsert<br/>batch_create / batch_update"| FEISHU["飞书开放平台<br/>多维表格 Bitable API"]
    DB --> UI["React + TypeScript<br/>AI 提效数据看板"]
    FEISHU --> UI
```

## 核心特性

1. **Figma 插件直连 (`figma-plugin/`)**：递归扫描选中画板或整页可见 `TEXT` 节点（提取 `node_id`、页面/画板名、图层路径、字号与宽高），直接提交本地 FastAPI 后端或复制 JSON。
2. **Function Calling + 自动校验与修复重试 (`backend/llm_extractor.py`, `backend/validator.py`)**：
   - 使用 OpenAI 兼容 Chat Completions `tools` 强制结构化输出；
   - 由 Pydantic v2 与确定性业务规则检查：**全量 `node_id` 覆盖（防遗漏/防幻觉 ID）、合法枚举、禁用术语清零、按钮 ≤ 12 字约束、有效英文译文、风险等级与标签逻辑一致**；
   - 校验不通过时将精确错误反馈给模型，最多自动修复重试 2 轮，失败时降级规则兜底并记录轨迹。
3. **飞书多维表格幂等同步 (`backend/feishu_client.py`)**：
   - `tenant_access_token` 自动获取与 TTL 缓存；
   - 自动检测并补建缺失文本列；
   - 按 `node_key`（`frame_name::node_id`）匹配现有记录，分别走 `batch_update` / `batch_create`，重复运行绝不产生脏数据。
4. **诚实的 LIVE / DEMO 分离与数据看板 (`frontend/`)**：
   - 未配置 `.env` 时可一键运行内置 48 节点智能影像 UI 样本（页面显式标示 `DEMO` 与 `Dry-Run`）；
   - 配置 `.env` 后自动切入 `LIVE` 真实大模型与真实飞书写入，并展示首轮/最终通过率、重试日志、Token 与耗时对比。

## 实测基准（LIVE 真机联调）

基于内置 48 节点跨 5 页面智能影像 UI 样本（`samples/insta360_studio_export.json`，按每批 12 节点分 4 批调用），在本地配置真实 OpenAI 兼容模型与飞书自建应用多维表格后实测如下（可由 `scripts/run_live_benchmark.py --mode live --sync-feishu` 复现）：

| 评测维度 | 实测结果 | 说明 |
| :--- | :--- | :--- |
| 调用模型与方式 | `deepseek-chat`（Function Calling） | OpenAI 兼容 `tools` 强制结构化输出 |
| 审核节点规模 | **48 节点**（5 页面 / 4 批次） | 覆盖按钮、标题、正文、提示与报错文案 |
| 端到端实测耗时 | **15.64 s**（单批 3.47 ~ 4.61 s） | 对比人工走查+翻译+入表基准（45 s/节点 ≈ **36.0 分钟**），单次节省约 **35.7 分钟** |
| Schema 自动校验通过率 | **100.0%（48/48）** | 首轮与最终通过率均为 100%，0 幻觉/遗漏 ID、0 禁用术语残留 |
| 检出文案风险 | **26 处**（高风险 13 / 中风险 13 / 通过 22） | 逐条输出规范中文、英文初译与可执行修改建议 |
| Token 消耗 | **11,475 Tokens**（6,792 in / 4,683 out） | 均摊约 239 Tokens/节点 |
| 飞书多维表格真机写入 | **48/48 条成功（零报错）** | 自动鉴权、自动补建 12 列并按 `node_key` 幂等写入 |
| Figma Desktop 真机闭环 | **已验证通过** | 本地导入 `manifest.json` 扫描文本节点，1.60 s 完成 LIVE 审核入库 |

## 快速开始

### 1. 配置环境变量（用于真实大模型与飞书联调）

```bash
cp .env.example .env
# 编辑 .env，填入你的 OpenAI 兼容 API Key（如 DeepSeek / 百炼 / 硅基流动）与飞书应用/多维表格参数
```

### 2. 启动本地服务与数据看板

```bash
chmod +x start.sh
./start.sh
```

打开浏览器访问 `http://127.0.0.1:8787`。

### 3. 导入 Figma Desktop 插件

1. 构建插件脚本：
   ```bash
   cd figma-plugin && npm install && npm run build
   ```
2. 在 **Figma Desktop** 中点击顶部菜单：`Plugins → Development → Import plugin from manifest...`，选择本项目的 `figma-plugin/manifest.json`。
3. 在任意设计稿中选中画板并运行插件，即可一键推送到本地后端。

### 4. 运行自动化测试与实测基准脚本

```bash
# 运行后端自动化测试
.venv/bin/pytest -v

# 运行 48 节点端到端提效基准（自动根据 .env 选择 LIVE 或 DEMO）
.venv/bin/python scripts/run_live_benchmark.py --mode auto --sync-feishu
```

## 目录结构

- `backend/`：FastAPI 服务、Pydantic Schema、确定性校验器、大模型 Function Calling 重试引擎、飞书多维表格适配器、SQLite 持久化
- `frontend/`：React 19 + TypeScript + Vite 提效数据看板
- `figma-plugin/`：Figma Desktop 插件源码与 `manifest.json`
- `samples/`：48 节点智能影像 UI 设计稿导出样本
- `scripts/`：可复现提效基准脚本
- `tests/`：校验器/重试循环、飞书幂等同步、FastAPI 端到端测试
