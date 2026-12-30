# 光枢（OptiFlow）协作外壳借鉴提案

> **来源与基线**：基于 2026-12-30 对《光研智汇 · ScholarWorkbench v2.2.0》的纯静态解包审查 + 端到端实测，对比 `OptiFlow` 当前 `release/v1.13.0` 基线整理。  
> **双端存放路径**（内容完全一致）：
> - 仓库侧（未跟踪）：`D:\dev\OptiFlow\docs\collab_shell_proposal_20261230.md`
> - 快速目录副本：`D:\学习\光枢_协作外壳借鉴提案_20261230.md`
>
> **分支提示**：`D:\dev\OptiFlow` 当前处于 `release/v1.13.0` 分支，**请勿直接在该发布分支提交**；立项实施前先切出独立特性分支（如 `feat/collab-shell`）。

## 核心判断

光研智汇强在「AI 原生产品壳 + 防伪审批契约 + 零门槛接入体验」；光枢的底层工程（共享语义 IR、确定性光度引擎、`commands.py` 单一真相源、20 房 Oracle 校准纪律）更硬。  
**改造原则：只借「协作外骨骼」，不动核心 IR、光度算法和轻量打包路线。**

---

## 一、5 项高投入产出比借鉴点（附落点与避坑）

### 1. 零依赖 `events.jsonl` → SSE 实时联动
- **借鉴点**：不引 Redis / MQ，任何进程（CLI / MCP / HTTP）执行动作后向 `events.jsonl` 追加一行 JSON，Web 服务通过 SSE（`text/event-stream`）实时推送给前端，实现无轮询进度更新与跨进程状态刷新。
- **光枢落点**：
  - `src/optiflow/api.py`（stdlib `ThreadingHTTPServer` 原生支持 `text/event-stream`）：新增 `GET /api/events`；
  - 运行态事件源：将 `standalone/runs/<run_id>/manifest.json` 的 `receipts[]` 同步追加写入对应 `events.jsonl`；
  - `src/optiflow/web/index.html`：订阅 `EventSource('/api/events')`，实时展示「DXF 解析 → 选灯 → 出 STF → DIALux 计算」阶段推进。
- **收益**：外部 Agent 调 `optiflow.mcp` 时，网页壳可实时同步进展，无需手动翻 `manifest.json`。

### 2. 「待审提案队列 + `rN` 乐观锁（`409 STALE_CONFLICT`）+ 一键 Undo」
- **借鉴点**：外部 AI（MCP / HTTP / CLI）写操作默认 `PROPOSE_ONLY`，只产生带 `base_rev` 与校验和的提案卡片；人类在界面核对可视化结果与 diff 后点击「采用」，正式版本号才推进 `rN → r(N+1)`；期间若正式稿已变动则返回 `409 STALE_CONFLICT`，且支持一键撤销最近一次正式修订。
- **光枢落点**：
  - 在 `src/optiflow/intent_actions.py`（已有白名单 + `dry_run=True` + diff 预览）与 `src/optiflow/project.py` 之上，统一收敛为提案队列；
  - 让 AI 产出的「布灯改参 / 换灯组合 / DALI 调光方案」均进入提案队列，卡片内直接挂载 `src/optiflow/viz.py` 生成的等照度图与 `Ē / U₀ / LPD` 变化 diff；
  - 人工点「采用」后才覆盖正式方案并触发 DIALux 终审。
- **必须避开的坑**：光研智汇将多张 `figure_run_matplotlib` 提案共用单一 `active_plot.json` 槽位，连续提多方案后采用第 1 个会把其余标为 `STALE` 冲突。**光枢应按 `room_id` 或独立 `proposal_id` 分槽位管理**，避免多房间/多方案互相踩锁。

### 3. 进程内随机 Cookie + CSRF Header 的「人类审批防伪边界」
- **借鉴点**：服务启动时在内存生成随机密钥（不落盘、不通过 MCP/CLI 暴露），同时签发 `HttpOnly; SameSite=Strict` Cookie 与 HTML 注入的 CSRF Header（如 `X-OptiFlow-Human-Token`），配合 `Host` / `Origin` 回环校验与 `hmac.compare_digest` 恒定时间比对；**绝不信任请求体自填的 `caller` 字段**。
- **光枢落点**：
  - 在 `src/optiflow/api.py`（当前无鉴权、仅靠回环地址兜底）补充约 40 行标准库鉴权逻辑（无需切 FastAPI）；
  - 重点保护高代价或不可逆接口：采纳提案、启动真跑 DIALux、覆盖正式交付、修改 LLM 网关配置。外部 AI 保持只读 + 提交提案。
- **必须避开的坑**：光研智汇的 `GET /api/settings` 漏挂 `require_human_approval` 且在回环口明文返回 `api_key`。**光枢若增加配置读取接口，必须同样挂载审批依赖并对密钥做掩码脱敏。**

### 4. 开箱即用的「AI 接入与工具调试」首页
- **借鉴点**：第一屏直接给出：自动填入本机绝对路径的 `mcpServers` JSON（一键复制）、纯 JSON 输出的薄壳 CLI 示例（`describe` / `overview` / `call`）、内置全部工具的 Schema 浏览器与「直接调用测试」按钮，以及随包附带给 Agent 阅读的 `SKILL.md`。
- **光枢落点**：
  - 复用 `src/optiflow/commands.py`（已有参数类型、默认值、`enum`、`help`）与 `src/optiflow/mcp.py` 的动态 Schema 导出逻辑；
  - 在 `src/optiflow/web/index.html` 新增「AI 接入与调试」Tab，零重复维护直接展示并调试所有注册命令。

### 5. 强隔离 `run_id` 资产目录 + 原子写（`os.replace()`）+ 跨模块资产清单
- **借鉴点**：所有产物严格按项目/运行隔离存放，写入统一走「临时文件 + `os.replace()`」原子替换；上游图表自动注册进工程共享资产清单，下游报告/演示模块直接挂载，杜绝手工搬图。
- **光枢落点**：
  - 强制所有产物路径包含 `run_id`（`runs/<run_id>/assets/`），彻底根治历史上 `work/report.json` 跨多个 run 共用覆盖的隐患；
  - 将 `src/optiflow/viz.py` 输出的等照度图、UGR 棒棒糖图、C0 图、核对叠图登记为结构化资产清单，供 `src/optiflow/report_assembler.py`（Markdown / DOCX）与前端预览直接引用。

---

## 二、明确**不要抄**的 3 个点（光枢现有路线更优）

1. **不抄打包路线（Electron + 490 MB 全量 Python，解压 853 MB）**  
   光枢已避开 Anaconda 2.3 GB 膨胀坑；继续坚持轻量 `.exe-env` + 零 CDN 单页壳。光枢真正的性能瓶颈在 DIALux GUI 搬运，不在前端框架。
2. **不抄多处手写工具清单**  
   光研智汇因多处手工同步，已出现 README/SKILL 写 29 个而实际注册 30 个的文档漂移。光枢必须守住 `commands.py` → `mcp.py` 单一真相源动态生成 Schema。
3. **不抄 OS AppContainer / AST 任意代码沙箱**  
   光研智汇需要三层沙箱是因为允许 LLM 输出任意 Matplotlib Python 代码执行；光枢采用「白名单结构化动作 + 确定性引擎 + IR 契约」，不执行模型生成的任意代码，工程边界更干净。

---

## 三、建议落地顺序与验收判据

| 阶段 | 改造内容 | 最小验收判据 |
|---|---|---|
| **Phase 1** | `runs/<run_id>/assets/` 强隔离 + 原子写 + 资产清单；`events.jsonl` → `GET /api/events` SSE 实时流 | 连续跑两次不同 `run_id` 产物零路径冲突；单步执行时前端无需刷新即收到对应 SSE 事件并更新状态 |
| **Phase 2** | `api.py` 人类审批边界（Cookie + CSRF + `Host`/`Origin` + 密钥脱敏）；统一提案队列 + `rN` 409 锁（按 `room_id`/`proposal_id` 分槽位）+ Undo | 伪造 `caller: "web_ui"` 且无 Cookie/CSRF 调写接口返回 `401`；并发或过期 `base_rev` 提交返回 `409`；同一批次为多个房间各提 1 个方案互不冲突；Undo 后正式态完整回退 |
| **Phase 3** | `web/index.html` 新增「AI 接入与调试」Tab（由 `commands.py` 动态驱动）+ 附带 `SKILL.md` | 新增 1 条 `commands.py` 动作后，MCP schema 与调试面板零额外改动同步出现；复制的 `mcpServers` JSON 可直接被外部 Agent 启动并调通只读命令 |

> 附注：本文仅作架构借鉴与排期参考，未修改任何现有源码或运行期产物。
