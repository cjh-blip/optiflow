# 光枢 / OptiFlow

**光学软件统一平台**：说一个目标，平台调用对应光学软件完成任务，给出结果或方案。

- 接入对象：DIALux（照明）、Zemax（成像/仿真）、Creo（CAD）
- 平台角色：工具集（对外暴露能力），编排交给 AI agent；平台另置统一入口
- 计划文档：`plans/20260910_光学软件统一平台骨架_计划.md`（计划库）

> **版本口径**：当前正式发布为 **光枢 v1.0.0**（2026-12-14，与 [optiflow-app v1.0.0](https://github.com/cjh-blip/optiflow-app/releases/tag/v1.0.0) 同步 Release，`dialux-compiler` 维持 `v0.11.0`，详见 [CHANGELOG.md](CHANGELOG.md)）；开发分支 `feat/v0.7-line-compose` 已本地渐进推进至 **v1.10.0**（元认知照明设计智能体离线闭环 + 跨角色混配与倾角/DALI 联合优化 + 多故障压缩基准，未合 `main` / 未发 Release / 未标 `v2.0.0`）。

## 架构一句话

```
目标 → 编排层（IR 是交接点）→ 能力声明层 → 适配器层 → 软件
```

适配器统一契约五方法：`capabilities / submit / status / result / cancel`。

![光枢五段链：图纸进、报告出](docs/pipeline.png)

第 ② 段「校验」的核对图长这样——`示例_小会议室` 真跑出来的，房间 5 点 / 48.0 m² / 9 件家具 / 12 灯位：

![核对图](docs/overlay.png)

## 快速开始

两端环境对照（命令只差解释器路径与 PYTHONPATH 注入方式，下文示例用 Windows 写法；`<python>` 换成你的解释器绝对路径）：

| 端 | 解释器 | PYTHONPATH 注入 |
|---|---|---|
| Windows | `<python>` | PowerShell：`$env:PYTHONPATH = "src"` |
| Mac | `~/anaconda3/envs/workshop/bin/python3` | `PYTHONPATH=src` 前缀；一键启动：双击 `启动光枢.command` |

实测环境：Windows 侧 Python 3.11.15 + pydantic 2.12；Mac 侧 Python 3.12（workshop 环境）。本机 `python3` 可能无依赖，勿用。

```powershell
# 依赖（pydantic / ezdxf / jsonschema / pytest）
<python> -m pip install -r requirements.txt

# P0 验收一：全部测试
<python> -m pytest tests/ -v

# 端到端演示（P0 假适配器 + P1 DIALux 文件层）
$env:PYTHONPATH = "src"
<python> -m optiflow.demo

# 金标准核对：迁移等价性（A）+ 与历史黄金文件的同语义比对（B2）
<python> scripts/verify_stf_parity.py
<python> scripts/verify_stf_parity.py --break-x   # 反向验证，应红

# 冻结基准核对 / 刻意重冻结（详见 tests/fixtures/README.md）
<python> scripts/freeze_stf_baseline.py
<python> scripts/freeze_stf_baseline.py --write    # 只在刻意改 STF 格式时用
```

## 目录

```
src/optiflow/
  ir.py          共享语义 IR（三家软件的交接点，不含任何软件名）
  job.py         异步任务模型 JobStatus / Progress / ResultSet
  project.py     项目模型（输入 + 产物 + 结果 + 版本）
  adapter.py     适配器契约 Adapter Protocol + CapabilityDecl
  registry.py    适配器注册表
  dispatcher.py  最小编排：按 kind 选适配器 → 提交 → 等待（不做消歧，见 orchestrator）
  orchestrator.py 编排层：任务分解 → 选能力（有歧义就报错）→ 拼流水线 → 校验结果
  pipelines.py   具体流水线：照明方案 = 算法层出方案 → 文件层落 STF
  service.py     服务门面：HTTP 与 MCP 共用的同一套入口（语义只在这一层）
  report_assembler.py 结果包 → 照明设计报告（Markdown 7 块 ＋ DOCX 导出；数值只从结果包取）
  api.py         HTTP 接口（stdlib http.server，零新增依赖）
  mcp.py         MCP server（stdio + tools 子集）
  geometry.py          共享几何原语（射线法 / 鞋带面积）—— 算法层与适配器共用
  eval_plan.py         计算面 / 计算点 / UGR 观察点 / 全室规则网格规划
  interior_context.py  室内门窗 / 分区吊顶 / 表面反射比语义合并
  furniture_catalog.py 外置 494 件 DIALux 家具库匹配器
  lampgate.py          在线灯具网关（Local / ieslibrary 两跳取件 + 缓存）
  resume.py            基于磁盘产物与 .evo 容器的五步断点续跑
  viz.py               Marching Squares 等照度图 / UGR 棒棒糖图 / C0 图 / 方案对比
  llm_client.py        OpenAI 兼容网关客户端（回环绕代理，无模型离线降级）
  purpose_infer.py     图纸空间与模糊家具语义用途辅助识别（Phase 7）
  intent_actions.py    白名单受控对话式改参 + diff 预览（Phase 7）
  gb_rag.py            GB/T 50034-2024 核验条文检索与 PDF 页码溯源（Phase 7）
  assumptions.py       三态输入假设审计与物理/标定边界声明（v1.1.0）
  sensitivity.py       4 维 What-If 敏感性扫描与 LLM 数值防篡改校核（v1.1.0）
  meta_strategy.py     4 套场景策略画像与 Tier 0/1 计算分层路由及跨角色策略（v1.2.0 / v1.8.0）
  physics_diagnoser.py 6 类物理归因诊断故障码（v1.3.0）
  self_correct.py      MAX_ROUNDS=3 有界自纠偏状态机与倾角/DALI 联合纠偏及 L2 人工跃迁（v1.4.0 / v1.8.0）
  lessons_memory.py    跨项目经验账本，仅作软提示（v1.5.0）
  illuminance_calibration.py  Oracle 校准两档误差带（v1.7.0，未满 20 房保持未标定）
  shell.py             极简壳的页面加载器
  web/index.html       单页「说目标 → 出结果」（自包含，不引 CDN）
  workbench/           通用自动化工作台（Task / Trigger / Flow / Dispatcher / Config）
  algo/                算法层（P2 / Phase 6）：先算后验的「算」那一半，纯 Python/NumPy
    lumen.py           光通量法：房间指数 / 利用系数 / 灯具数量 / 平均照度
    layout.py          布灯排布：居中网格 + 距高比约束 + 边缘间距因子
    uniformity.py      逐点法与 LM-63 IesDistribution：均匀度 U0 / U1（支持 tilt_deg）
    photometry_eval.py A1 进程内 IES 评估、响应矩阵与 Top-K 快速选灯（支持 tilt_deg / role）
    tilt_role_opt.py   跨角色多品牌混配与 (tilt_deg, dimming) 联合优化（v1.8.0）
    dimming.py         DALI 调光线性求解（PGD + BB + 节能/舒适加权）
    engine.py          串起来：TaskSpec → 方案 + 合规判定 + 诚实性说明
  adapters/
    fake.py             假适配器（P0 端到端用）
    lumen.py            LumenPlannerAdapter（P2，算法层接进平台契约）
    dialux/             DIALux 文件层适配器（P1）
      dxf.py             DXF → IR（ezdxf）
      _chain.py          房间环几何后处理
      xlsx.py            XLSX 解析（可选，pandas/openpyxl）
      stf.py             IR → DIALux STF
      report.py          报表 PDF → 照明结果包（schema v1；表格走 span 坐标）
      adapter.py         DialuxAdapter（capabilities / submit / status / result / cancel）
  demo.py        命令行演示入口（P0 假适配器 + P1 文件层 + P2 先算后验三段）
src/            被搬测试的 import 闭包（core / planner / validator / executor / tasks）
                保持 dialux-compiler 原包路径，原因见 BLOCKED.md B-2
spec/            ir.schema.json（validator 的宪法文件）
tests/           平台测试 + 从 dialux-compiler 搬来的测试
scripts/         一次性搬运脚本 + 金标准核对脚本
```

## 算法层（P2）

**先算后验**：算法层毫秒级出方案，DIALux 只做校核。

```python
from optiflow.algo import plan_layout
plan = plan_layout(task)      # 纯计算，不需要 DIALux 在场
plan.compliant                # 平均照度与均匀度是否都达标
plan.metric("uniformity_u0")  # 均匀度（逐点法，仅直射，保守下界）
plan.warnings                 # 模型边界与调整代价，必须给用户看
```

两个实测出来的建模结论，写在代码注释里防止被「优化」掉：

- **房间角落暗是因为边缘灯离墙太远，不是灯不够多**。31 盏灯时把边缘间距因子从 0.50 收到 0.25，
  U0 从 0.52 升到 0.69；而把灯数从 31 加到 100 只能到 0.52。
  （口径注 2026-10-05：以上为 2026-09 脱敏前数据的实测结论；现行示例数据对应口径为 36 盏、0.50 → 0.67。）
- **逐点法不含墙面二次反射**，所以算出的 U0 是**保守下界**（二次反射先照亮最暗的角落）。
  拿它当设计门槛偏严，不会偏松。

## 编排层

```python
from optiflow.orchestrator import Orchestrator
from optiflow.pipelines import lighting_plan_pipeline

run = Orchestrator(registry, project=project).run(lighting_plan_pipeline(), task)
run.ok            # 每步都跑完 + 所有校验通过
run.steps         # 每步用了哪个适配器、job_id、结果
run.checks        # 逐条校验结论（含跨步骤对账）
```

四个职责，对应架构图那一层：

1. **任务分解**：`Step.build` 从上下文构造本步的 TaskSpec；
2. **选能力**：`kind + tags` 选中**唯一**适配器，**有歧义就 `AmbiguousAdapter` 报错**——
   猜错的代价是一条跑到一半才发现走错通道的流水线；
3. **拼流水线**：两段之间靠**产物文件**衔接（`export` 读 `plan` 写出的 plan.json
   重建 Fixture 列表），不是内存对象——文件可以被人打开核对；
4. **校验结果**：带 `target` 的 Metric 逐条对账，跨步骤指标也一致对账
   （「算出来 31 盏、导出去 28 盏」这种掉队只有对账才发现）。

## 对外接口（HTTP + MCP）

**暴露什么**（契约）与**怎么暴露**（传输）是两件事。所有语义都在 `service.py`，
`api.py` / `mcp.py` 只做协议翻译——否则同一个目标用 HTTP 问和用 MCP 问会给出不同答案，
而 AI agent 两条路都会走。

### HTTP

```bash
<python> -m optiflow.api --port 8765
```

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活 |
| GET | `/capabilities` | 各适配器的能力声明（含 `limits`） |
| GET | `/pipelines` | 可用流水线及每步走哪条通道 |
| POST | `/run` | 同步跑一条流水线 → 结果 + 校验结论 |
| POST | `/import-dxf` | DXF（base64）→ IR ＋ 完整性检查清单 ＋ 房间概要 |
| POST | `/assemble-report` | DIALux 报表 PDF（本地路径）＋ 判据表 → 照明设计报告（Markdown） |
| POST | `/jobs` | 异步提交 → `job_id` |
| GET | `/jobs/{id}` | 进度 |
| GET | `/jobs/{id}/result` | 结果 |
| POST | `/jobs/{id}/cancel` | 请求取消 |

**安全边界**：默认只绑回环地址，host 不是回环地址时必须显式 `--allow-remote`，
否则当场报错。**这个接口没有鉴权**——它是给本机 AI agent 用的工具接口，不是公网服务。

### MCP

```json
{
  "mcpServers": {
    "optiflow": {
      "command": "python",
      "args": ["-m", "optiflow.mcp"],
      "cwd": "<optiflow 仓目录>",
      "env": {"PYTHONPATH": "src"}
    }
  }
}
```

工具：23 个，全部由 `src/optiflow/commands.py` 的 `COMMANDS` **运行时派生**，命名 `<域>.<动作>`
（`furniture.*` / `ir.*` / `plan.*` / `report.*` / `service.*` / `workflow.*`）。新增命令自动出现在
`tools/list`，所以这里**不再列举清单**——旧版手抄一份，删了 7 个 `optiflow_*` 之后它就成了错的。
旧名对应的能力：`optiflow_capabilities` → `service.capabilities`，其余六个 → `workflow.*`。

自检：`python -m optiflow.mcp --self-check`

> **实现范围说清楚**：实现了 MCP 的 stdio 传输与 `initialize` / `ping` /
> `tools/list` / `tools/call`。这是 tools 子集，**不等于覆盖全部规范**
> （没有 resources / prompts / sampling / roots，也没有 stdio 之外的传输）。

## 极简壳（P5）

```bash
<python> -m optiflow.api --port 8765
# 浏览器打开 http://127.0.0.1:8765/
```

根路径 `/` 直接吐单页界面（给人看），机器要的端点清单在 `/endpoints`。

页面自己就是用户：填房间尺寸与目标照度 → 出方案 → 看逐条校验 → 下载 DIALux 能导入的 STF。
界面里**同时显示「这份方案的适用边界」**——只给漂亮数字不给边界的界面，
比没有界面更危险，用户会拿它当结论用。

无构建步骤、无前端框架、不引 CDN（离线也能开）。命令行走一遍同样的链路：

```bash
<python> scripts/shell_journey.py
```

## 两条 IR 纪律

1. `TaskSpec.extra` 是逃生舱：适配器私有参数一律走它，不为某个软件往 IR 加字段。
2. IR 里不出现软件名（`dialux` / `zemax` / `creo`）；出现即为设计错误。`tests/test_ir.py` 有守卫测试。

## 判卷标准

STF 的判卷标准是**迁移等价性**，参照物在本仓冻结：

- 基准：`tests/fixtures/mvp3_lums_baseline.stf`（源仓导出器输出逐字节固化）
- 守护：`tests/test_stf_golden_baseline.py`（逐字节比对 + 两条反向验证）
- 来历与换基准流程：`tests/fixtures/README.md`

> 任务书原本指定的「黄金文件」`build/mvp3_lums.stf` 是 MVP3 之前的过期产物（旧灯具格式），
> 源仓自己也生不出它，已降级为历史档。详见 `BLOCKED.md` B-1。

## 已知边界

1. **干净 clone 会少跑 2 条测试**：`test_exporter_stf.py` 有两条 `skipif` 依赖 `build/` 产物
   （`room_layout.json` / `test_room_1.stf`），而 `build/` 在 `.gitignore` 里。是 skip，不是失败。
   实测：本机全量 `854 passed, 10 skipped`（2026-12-14，146.90 秒）；跳过项都是缺外部产物的用例，干净 clone 会跳更多。
2. **`.gitattributes` 强制 `*.stf` 保持 LF**：本机 `core.autocrlf=true`，CRLF 会让按字节比对的
   判卷基准在干净 clone 里假红（实测 2506B vs 2384B），已加防护并复测通过。
3. **双 pythonpath 将长期保留**：`pyproject.toml` 同时挂 `"src"` 与 `"."`。被搬测试的
   import 闭包（executor/uia 等）被「不可改的断言」钉死在 `src/` 顶层，无法收敛
   （见 `BLOCKED.md` B-2）；主链路自身的自包含不受影响（有守卫测试）。
4. **`requirements.txt` 必须纯 ASCII**：pip 按系统 locale（本机 GBK）解码它，中文注释会导致安装中断。
5. **取消的粒度是「步」**：流水线能在步与步之间停下，停不下正在跑的那一步
   （那要各适配器自己实现 `cancel`）。API 与工具的描述里写的都是这个粒度。
6. **HTTP 接口没有鉴权**，只绑回环。别把它暴露到公网。
7. **壳已有真浏览器端到端**（2026-09-25）：`tests/test_shell_browser.py` 用 Playwright 在
   真浏览器跑完整旅程（表单 → 出方案 → 校验全绿 → 下载 STF）；缺 playwright/浏览器时 skip。
   静态校验（`node --check`、标签配对、fetch 路由对照）与 `scripts/shell_journey.py`
   仍在，作为无浏览器环境的替代证据。
8. **`--validate` 已自包含**（2026-09-25）：validator 已迁入 `optiflow/validator`，schema 随包
   （`src/optiflow/spec/`）。`grep "from src\." src/optiflow/` 为空——主链路与校验路径均不依赖
   搬运件闭包（有守卫测试，见 `BLOCKED.md` B-10）。
9. **`Dispatcher` 本身不做消歧**：它只按 `kind` 取注册表里**第一个**声明它的适配器。
   `LumenPlannerAdapter` 与 `DialuxAdapter` 都声明 `kind="layout"`（处理同一类任务、深度不同），
   所以直接用它会有「换一下注册顺序就换个通道」的坑（实测踩过）。
   **要跑多步流水线请走 `Orchestrator`**：它按 `kind + tags` 选唯一的适配器，选不唯一就报错。
10. **STF 默认写 GBK/CP936（2026-10-08）**：DIALux evo 的 STF 导入器按 CP936 读文本，写 UTF-8
    会让中文房名变乱码（真机回归结论：GBK 写出即解）。`write_stf()` 默认已改，CLI 加 `--encoding`
    可覆盖；GBK 表外字符会抛 `UnicodeEncodeError`（strict），不静默丢字。
11. **凹房间支撑（2026-10-08）**：遮挡判定用「线段与房间边求交」（较采样法快 27×）；
    排布仍按外接矩形网格，轮廓外的位置会被剔除并报警（与导出保持一致，有跨步骤护栏兜底）。
12. **灯库默认内置（2026-12-08）**：`assets/ies/` 自带 26 份厂商 IES，`GUANGSHU_LAMP_LIB`
    不设即用；设成 `off`（不分大小写）＝明确关闭并如实标「未接入」；设成别的值就**当路径**，
    路径不通只报原因、**不静默回落到内置库**（否则用户的错路径会被藏起来）。

## 阶段状态

| 阶段 | 状态 |
|---|---|
| P0 骨架（IR + 契约 + 假适配器端到端） | ✅ 完成（11 条测试） |
| P1 DIALux 适配器 | ✅ 文件层 + **真机链全自动**（DXF 解析 / STF 导出 / DialuxAdapter；报表导出六步 `mode→print→printer→save→wait→done` 全自动，单跑 16.5 秒，2026-10-23 全链通；机读通道＝报表 PDF→文本层） |
| P2 算法层（光通量法） | ✅ 完成（利用系数法布灯 + 逐点法均匀度 + 求解器；支持任意多边形房间轮廓） |
| 编排层 | ✅ 完成（任务分解 / 选能力 / 拼流水线 / 校验结果） |
| 对外接口（HTTP + MCP） | ✅ 完成（服务门面 + HTTP 接口 + MCP server） |
| P5 极简壳 → APP | ✅ 完成（单页「导入 CAD → 说目标 → 出结果 → 下载 STF」） |
| 结果包抽取器（报表 PDF → schema v1） | ✅ 完成（2 页 / 29 页 / 31 页版全字段，含逐灯坐标；UGR 已落地：点记录列表，多观察点就绪；2026-10-28 补 UGR 摘要行兑底＋CCT 混色温报范围） |
| DXF 导入（评价点①） | ✅ 完成（`/import-dxf` + 壳上完整性检查 + 确认带入） |
| 报告组装器（评价点④） | ✅ Markdown ＋ DOCX 主路径完成（7 块；PPT 导出待接） |
| P1② DIALux 真机 UI 与落灯 | ✅ **已跑到底**（2026-10-11 同源链：房间/家具/灯具/计算/31 页报表，逐位对账成立；灯具以阵列形态建成） |
| 真机链动作契约 | ✅ 前置条件四节定案（空项目导入 / 另存不覆盖 / UGR 真灯 / 家具口径 `furniture.from_ir` 单源，2026-10-28） |
| Phase 6 离线光度与校准脚手架 | ✅ `IesDistribution` / A1 直接照度评估 / DALI 调光 / SVG 看板 / Top-K 快选 / `calibrate_oracle.py` 已落地；因历史实测仅 1 种独立房型（`< 20`），标定状态严格保持 `uncalibrated_relative_ranking_only` |
| Phase 7 受控大模型与 RAG | ✅ `llm_client` / `purpose_infer` / `intent_actions` / `gb_rag`（`v1.0.0`，无模型配置时 100% 离线确定性自足） |
| v1.1.0–v1.10.0 元认知设计智能体与对标硬增量（离线闭环） | ✅ `assumptions` / `sensitivity` / `meta_strategy` / `physics_diagnoser` / `self_correct` / `lessons_memory` + `build_calibration_band()` 已落地；新增 `v1.7.1`（B-14 HTTP DELETE 闭环）、`v1.8.0`（`tilt_deg` + `algo/tilt_role_opt.py` 跨角色混配与倾角/DALI 联合优化）、`v1.9.0`（壳侧零依赖 2.5D/3D 轴测预览）、`v1.10.0`（多故障 `<= 3` 轮 / `< 500 ms` 离线压缩基准）；因沙箱跨桌面隔离与 `< 20` 独立房型实测，维持 `uncalibrated_relative_ranking_only`（未标 `v2.0.0`） |
| P3 Creo 适配器 | ⛔ 需装机（本机未装 Creo/PTC） |
| P4 Zemax 适配器（ZPL 降级路） | ⛔ 需装机（本机未装 Zemax） |

---

## 参考与许可

- **工作台架构参照 [BetterGI](https://github.com/babalae/better-genshin-impact)（better-genshin-impact，GPL-3.0）**：借鉴其
  任务分层与触发器调度的**架构与设计**（实时触发器 / 独立任务 / 任务编排），**未复制其源码**；
  相关模块在文件头逐处标注了对应关系（如 `workbench/dispatcher.py`、`tasks/dialux/*_trigger.py`、`executor/uia/driver.py`）。
- 本项目自身代码为 **MIT**（见 `LICENSE`）；引用第三方项目的名称与链接仅为出处标注。
- **借用范围比对（2026-10-12，只读）**：对 `ITaskTrigger` / `TaskTriggerDispatcher` 与我方 `Trigger` / `Dispatcher` 逐处比对——字段为同义映射且已逐处标注，方法分解与机制均不同（我方不截图、不跟踪游戏窗口、无掩码窗口/GC 调度）；**未见表达级／代码级复制**。比对范围与结论由维护者留档。
