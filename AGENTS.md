# OptiFlow（光枢）项目规则

## 定位

光学软件统一平台。说目标 → 调软件 → 给结果。当前 P0-P5 全部完成，DIALux 真机链**已全自动**（报表导出六步，2026-10-23 全链通，单跑 16.5 秒）；
结果包抽取器、DXF 导入（评价点①）已落地。阶段状态见 `README.md`，执行记录见 `PROGRESS.md`。

## 红线

1. **冻结源仓只读**：dialux-compiler 源仓（Windows 侧 `<dialux-compiler 源仓>`）冻结为保底，
   只允许 bug 修复；通用件搬运是一次性动作，此后两仓独立演化（本仓 ⊥ 源仓）。
2. **禁止双向同步**：搬完在源仓 KANBAN 记一笔，不来回倒。
3. **不在别人未提交的半成品上叠改**。
4. **照明项目细节不外发、不录屏**；两仓 GitHub（cjh-blip）为唯一发布源。Windows 侧**禁推 `main`/`master`、可推 feature 分支**（pre-push 钩子只拦 main/master），
   推前跑 `bash scripts/pre_push_check.sh`（没装依赖会跳过项并标注，不算过）。公开仓的**分支同样要过脱敏扫**，不是只有 main 要过。
   依据：交接区 2026-10-13《规矩_GitHub管理与分支推法》（cjh 已批），钩子与文档两处口径必须一致。
5. `D:\dev\dialux-references` 只读；`D:\dev\dialux-reconstruction-20260910` 默认不碰。

## 设计纪律

- IR 只表达共享语义；任何软件私有参数走 `TaskSpec.extra`。
- IR 里不出现软件名，`tests/test_ir.py` 有守卫测试。
- 适配器能力必须**先声明后实现**：做不了的事写进 `CapabilityDecl.limits`，尤其是 DIALux 的 UI 层。
- 脆弱实现（如 UIA 驱动）在文件头标 `FRAGILE`。
- **真机结论回流**：真机跑出的结论要变成代码里的默认值或测试（例：STF 写 GBK、UGR 支持），
  不停在手工链路里。

## 环境（两端）

| 端 | 解释器 | 备注 |
|---|---|---|
| Windows | `D:\dev\anaconda3\python.exe`（3.11） | PowerShell 注入 `$env:PYTHONPATH = "src"` |
| Mac | `~/anaconda3/envs/workshop/bin/python3`（3.12） | `PYTHONPATH=src` 前缀；双击 `启动光枢.command` 一键起服务 |

- 依赖：pydantic v2、pytest、**ezdxf**（DXF 解析）、**jsonschema**（validator）；
  可选 `pandas`/`openpyxl`（`xlsx.py` 的惰性通路）。声明见 `pyproject.toml` 与 `requirements.txt`。
- 测试：`python -m pytest -q`（两端同一套）。
- `requirements.txt` **必须保持纯 ASCII**：pip 会按系统 locale（Windows 本机 GBK）解码它。

## 当前状态与下一步

**阶段状态只在 `README.md`「阶段状态」表里，本文件不复述。**
（2026-12-07 收口：原先这段停在 10-08，还写着「下一步：报告组装器」，
而 README 里报告组装器已完成，两边打架。）

跨仓的现役状态、待办与最近三天记录看 `D:\homework\optiflow-app\dev-state.md`。

## 协作体系（现役）

- **DSH 桌面版**（DeepSeek Harness）：Windows 侧长编码与真机驱动（DIALux UIA）。
  模型配在 `~/.dsh/settings.yaml`，型号随供应商换（不在此钉死）。
- **Hanako**：Windows 侧统筹、文档、协调与代码改动；Mac 侧负责 main 合入与发布。
  （2026-12-07 更正：旧写「Hanako：Mac 侧开发」，与 2026-10-28 的分工改定不符。）
- 本仓历史：P0 骨架期由 AI 助手执笔，P1 起转入 DSH/多体协作。
- 权限边界与体系沿革见 `docs/agent-spec.md`；本文件是协作体系的唯一真身。


## 推送门（公开仓，2026-10-13 起）


> ⚠️ 判退出码时**别把脚本接进管道**（`if script | tail; then` 判的是 `tail` 的状态，会把门的结果遮住）；要截输出就 `set -o pipefail`。
推之前必须过：`bash scripts/pre_push_check.sh`（① 关键词扫：本机路径硬拦、项目名公开仓硬拦 ② 全量测试 ③ 跨语言断言 ④ ruff——**版本绑 `ruff==0.15.1`**（requirements.txt 同款）；0.17 起默认规则变更会报 800+ 条，**禁止靠加宽配置做绿**，装错了先降级再跑 ⑤ 跨仓同图断言：`src/parser` 收编副本 vs `dialux-compiler/src/parser` 真相源，同 fixtures 双跑逐字相同；**无条件调用**（2026-12-08 起不再包 `if`），没给 `GUANGSHU_DC` 时脚本自己 exit 2 ＝「未验证」，按不过处理；分叉即红）。
门不过就不推。**首推教训**：本机路径与项目名曾提交进历史，改工作区无用 —— 必须改历史才干净。

## 目录关系（别搞混）

- `src/optiflow/` = 平台本体（IR / 校验 / 适配器 / 报告 / 摘要 / 动作注册表 `commands.py`）。
- `src/{core,executor,planner,tasks,validator}` = 从 **dialux-compiler** 搬来的 **import 闭包副本**（历史包袱，见 `BLOCKED.md` B-2）。
  **已与上游分叉**（`driver_plan.py` / `planner/core.py` / `validator/__init__.py` 内容均已不同，且缺 `executor/uia/furniture.py`）：
  - 本副本**冻结，不再新增**；
  - **真机链的真相源在 `dialux-compiler` 仓**（UIA 驱动、STF 导出、抽数脚本都在那边，只在 Windows 上跑）；
  - 收编方向：把真机链登记成动作接进 `commands.py`（见 `docs/action-contract.md` 的「待收编」），**不要**拿本副本当基准反向同步。
- `src/parser/` = **解析器受控收编**（第三刀 · 刀A，2026-10-19；cjh 同日翻卡授权）：
  - **真相源 = `dialux-compiler` 仓 `src/parser/`**（cjh 10-13 拍板：解析真相在那边，本仓不持有第二套口径）；
  - 本仓自带一份实现供离线链进程内 import，**与真相源逐字节相同，唯一差异 = `dxf.py` 5 行 `_chain` 绝对导入改相对导入**（dc 用 `src.parser._chain`，本仓包路径是 `parser._chain`）；
  - **同步规矩：改解析先改真相源，再同步本副本**（不要反向）；发现分叉由门 ⑤ `scripts/cross_parser_parity.py` 拦（同 fixtures 双跑逐字相同，含 room id）；
  - `optiflow/adapters/dialux/{dxf,_chain,xlsx}.py` 自此是**薄壳**（只重导出公开面），业务代码只 import 薄壳，解析逻辑在本仓只存在于 `src/parser/`。
- 界面两条线（Hana App 版 / 独立桌面版）是**私有仓**，不在本仓；它们共用的 HTML 面板与 `metrics.js` 口径在 App 仓，与本仓的共同接口是动作注册表。
