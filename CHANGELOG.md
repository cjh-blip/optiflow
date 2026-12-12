# 变更记录

> 版本号以 `CHANGELOG.md` 顶部为准；只有合入 `main` 时才对外发版。
> 口径：PATCH 只修 bug，MINOR 加能力（旧产物照读），MAJOR 断兼容。

## 未发布（`feat/v0.7-line-compose` 分支演进）

- 文档与配图对齐：首屏配图替换为五段链数据流图与真实核对图（生成脚本 `docs/make_diagrams.py` 入库）；测试基线更新为 2026-12-09 实跑 `762 passed / 10 skipped`。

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
