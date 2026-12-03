# Design Ops Copilot (v2.0)

面向全球化体验设计团队的 **AI 全栈双向提效工作台**：**Figma Desktop 双向插件（扫描提取 / 图层聚焦定位 / 自动加载字体一键写回与撤销） ⇄ OpenAI 兼容大模型 Function Calling 自动校验与修复重试 ⇄ 飞书开放平台多维表格（彩色单选字段 / `node_key` 幂等更新保留人工定稿 / 双向拉回 / 群机器人交互卡片） + React 提效数据看板与可配置术语规则库**。

## 为什么做这个工具

在软硬件与全球化 App 的体验设计交付中，设计师完成 Figma 界面稿后，通常要手工把几十上百条文案复制到飞书多维表格、核对禁用术语与中英混排、检查按钮截断与报错引导、翻译英文初译，等产品经理改完定稿后还要一条条粘回 Figma。本项目将整条重复人工链路做成**双向工程闭环**：

1. **Figma → AI 审核 → 一键写回画布**：在 Figma 插件里直接查看风险清单、点击定位问题图层、自动加载混排字体一键替换文案（并支持一键撤销还原）。
2. **AI 审核 → 飞书多维表格 → 人工精修 → 拉回 Figma**：多维表格自动创建彩色单选风险标签与 `最终定稿` / `已回写Figma` 列，二次同步严格保护产品经理在 `最终定稿` 里的人工修改不被覆盖；插件与看板支持一键把飞书定稿拉回 Figma 画布。
3. **团队通用化配置**：任何行业团队都可在网页端可视化编辑自己的「禁用词 → 规范词」术语库、按钮字数上限与补充 Prompt 规范，并一键导出 Excel 友好的 UTF-8 BOM CSV 或推送飞书群机器人交互卡片。

## 整体架构（双向闭环）

```mermaid
flowchart LR
    FIG["Figma Desktop 双向插件<br/>(TypeScript / dynamic-page)<br/>扫描 · 定位 · 加载字体写回 · 撤销"] -->|"POST /api/runs/extract"| API["FastAPI 本地服务<br/>(localhost:8787)"]
    API -->|"审核结果 & 飞书定稿回传"| FIG
    API --> LLM["OpenAI 兼容大模型 API<br/>Function Calling"]
    LLM --> VAL["Pydantic v2 Schema<br/>+ 可配置术语/业务规则校验"]
    VAL -->|"校验失败回传精确错误<br/>定向修复重试 (≤2次)"| LLM
    VAL --> DB["SQLite 持久化<br/>(runs / items / rules)"]
    DB -->|"node_key 幂等 Upsert<br/>彩色单选 + 保护最终定稿"| FEISHU["飞书开放平台<br/>多维表格 Bitable API"]
    FEISHU -->|"GET /api/feishu/pull<br/>拉取人工定稿回写 Figma"| API
    DB -->|"Interactive Card"| BOT["飞书群自定义机器人<br/>Webhook 卡片通知"]
    DB --> UI["React 19 + TypeScript<br/>提效看板 · 飞书视图 · 规则库"]
```

## 核心特性（v2.0）

1. **Figma 双向插件 (`figma-plugin/`)**：
   - 自动跳过纯数字/分隔符噪声节点（可开关），递归提取可见 `TEXT` 节点与图层路径；
   - 插件内三栏交互：**扫描提交 / 审核与回写 / 飞书拉回**；
   - 基于 `figma.getNodeByIdAsync` + `scrollAndZoomIntoView` 实现点击即聚焦问题图层；
   - 基于 `getRangeAllFontNames` + `Promise.all(loadFontAsync)` 安全支持混排字体节点一键写回画布与一键撤销，并自动回传 `已回写Figma` 状态。
2. **Function Calling + 可配置规则自动校验引擎 (`backend/llm_extractor.py`, `backend/validator.py`)**：
   - 支持任意 OpenAI 兼容端点（DeepSeek / 阿里云百炼 Qwen / 硅基流动 / OpenRouter 等）；
   - Pydantic v2 + 确定性业务规则校验：**全量 `node_id` 覆盖（防遗漏/防幻觉 ID）、自定义禁用术语清零、按钮字数上限约束、有效英文译文、风险与标签逻辑一致**；
   - 校验不通过自动回传精确错误并定向修复重试（最多 2 轮），超限降级规则兜底并记录完整日志。
3. **飞书多维表格双向同步 & 群机器人卡片 (`backend/feishu_client.py`)**：
   - `tenant_access_token` 自动获取与 TTL 缓存；
   - 自动创建原生**彩色单选字段**（`风险等级` / `文案类型` / `校验状态`）、`最终定稿` 人工编辑列与 `已回写Figma` 复选框（并支持把旧纯文本表一键原地升级为彩色单选）；
   - `batch_update` 按 `node_key` 幂等更新且**不覆盖人工修改的 `最终定稿`**；支持 `GET /api/feishu/pull` 双向拉回与群机器人 Interactive Card 推送/预览。
4. **React 19 提效看板、规则管理与导出 (`frontend/`)**：
   - 三栏切换：**提效数据看板 / 飞书双向视图 / 规则与术语库**；
   - 显式区分 `LIVE`（真实大模型 / 真实飞书）与 `DEMO`（本地回放），支持 Excel 直开 CSV（UTF-8 BOM）与 JSON 导出。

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
| 飞书多维表格真机双向联调 | **48/48 条写入 & 拉取零报错** | 实测自动建列、幂等写入与 `GET /api/feishu/pull` 双向拉回 |
| Figma Desktop 真机闭环 | **已验证通过** | 本地导入 `manifest.json` 扫描文本节点，1.60 s 完成 LIVE 审核入库 |

## 快速开始

### 1. 配置环境变量（用于真实大模型、飞书多维表格与群机器人）

```bash
cp .env.example .env
# 编辑 .env，填入你的 OpenAI 兼容 API Key 与飞书应用/多维表格参数（FEISHU_WEBHOOK_URL 可选）
```

### 2. 启动本地服务与数据看板

```bash
chmod +x start.sh
./start.sh
```

打开浏览器访问 `http://127.0.0.1:8787`（或 `http://localhost:8787`）。

### 3. 导入 Figma Desktop 双向插件

1. 构建插件脚本：
   ```bash
   cd figma-plugin && npm install && npm run build
   ```
2. 在 **Figma Desktop** 中点击顶部菜单：`Plugins → Development → Import plugin from manifest...`，选择本项目的 `figma-plugin/manifest.json`。
3. 选中画板运行插件，即可一键提取审核、定位问题图层、自动加载字体写回画布（支持撤销）或直接同步/拉回飞书多维表格。

### 4. 运行自动化测试与实测基准脚本

```bash
# 运行全套后端自动化测试（校验器重试、动态术语库、飞书彩色字段/幂等/双向拉回/群卡片、CSV导出）
.venv/bin/pytest -v

# 运行 48 节点端到端提效基准（自动根据 .env 选择 LIVE 或 DEMO）
.venv/bin/python scripts/run_live_benchmark.py --mode auto --sync-feishu
```

## 目录结构

- `backend/`：FastAPI v2 服务、Pydantic Schema 与动态规则配置、校验器、大模型 Function Calling 重试引擎、飞书多维表格双向与群卡片适配器、SQLite 持久化
- `frontend/`：React 19 + TypeScript + Vite 三栏提效看板（看板 / 飞书双向视图 / 规则与术语库）
- `figma-plugin/`：Figma Desktop 双向定位与安全写回插件源码与 `manifest.json`
- `samples/`：48 节点智能影像 UI 设计稿导出样本
- `scripts/`：可复现提效基准脚本
- `tests/`：8 组后端端到端与模块自动化测试
