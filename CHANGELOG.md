# 变更记录

> 版本号以 `CHANGELOG.md` 顶部为准；只有合入 `main` 时才对外发版。
> 口径：PATCH 只修 bug，MINOR 加能力（旧产物照读），MAJOR 断兼容。

## v0.11.0 — 2026-12-14

与 `optiflow-app v0.11.0`、`dialux-compiler v0.11.0` 同批完成两轮真机闭环验收，并补齐离线光度评估、断点续跑与容器快检能力。

### 主要变化

- **多工作面与计算点报告抽取（Task 1.2）**：支持真机 4 行计算点（`CP1~CP4`，无 `u0`）与多页多工作面（15/15 桌面）去重回读。
- **评价计划、容器快检与室内语境（Task 2.1 / 2.2 / 2.4）**：新增 `eval_plan`（`evaluation_mode` 路由 + UGR 坐席观察点 + 全室标准网格）、纯标准库 `.evo` STEP 容器毫秒级快检 `evo_container`，以及 `interior_context` 合并与 STF 分区挂高/反射比导出。
- **五步断点续跑与进程安全（Task 3.1 / 3.2）**：新增基于磁盘产物与 `.evo` 硬证据的 `resume` 幂等恢复引擎、损坏 PDF 异常捕获，以及 `.server.lock` 防双实例互杀与 `.evo` Z 坐标只读实证单测。
- **离线光度评估、DALI 调光与矢量看板（Task 6.1 / 6.1B / 6.3）**：新增纯 NumPy `IesDistribution` / `photometry_eval`、`dimming` 线性调光求解器（`E = A w`）与 `viz.py` 纯 SVG 看板/多方案对比生成。
- **文档与测试基线**：`cross_parser_parity.py` 4/4 一致；全量 `pytest -q` 实测 `795 passed / 10 skipped`（2026-12-14）。

## v0.6.6 — 2026-12-09

与 `optiflow-app v0.6.6`、`dialux-compiler` 同批完成真机四步端到端验证（`Ē=516 lx`）。

### 主要变化

- **灯库与配光**：内置 26 份厂商 IES，补齐源码/扁平/冻结三种布局查找链。
- **判据与解析口径**：拆出视频会议室 750 lx（区分普通会议室 300 lx）；报告每工作面一行、计算点行不报均匀度；圆桌/三角桌由直接判点改为 `ask_kind=build`；208 家具排除名单按主房间 bbox 限图；同步 `dialux-compiler` 量化边界翻转修复。
- **报告与多面抽取**：打印报告解析支持多工作面与计算点行；`report_assembler` 接入 DOCX 组装；缺失层高时按假设值显式标明。
- **工作流与 MCP**：切换至官方 MCP SDK（工具表运行时派生）；`run_manifest` 增加 `begin/end_activity` 在途标记、`READY` 静止态与同源 `.evo` 校验；拒绝把预测值写入实测字段。

## v0.4.0 — 2026-10-27

平台阶段收口（`430 passed / 3 skipped`，ruff 0 errors）。

- 打通真机报表六步全自动（`report-mode → print → printer → save → wait → done`）。
- 补全隔离环境下的编码、家目录与包定位依赖，推送门词表外置到仓外读取。
