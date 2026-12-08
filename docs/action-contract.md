# 动作契约（Action Contract）

> **唯一权威**。可执行版本在 `src/optiflow/commands.py`；本文是它的说明与边界。
> 改了动作的参数或返回，**本文与 `tests/test_commands.py` 必须同步改** —— 契约漂移比代码漂移贵。

## 一句话

平台层的动作只定义一次：`COMMANDS = {id: {handler, params, returns, description}}`。
四个前端（`api.py` 的 HTTP、`mcp.py`、两个 `-m` CLI、以及外部壳与 agent）一律**查表派发**，
不各自直接摸 core 函数。

为什么值得这么做：现在光枢的动作散在各个前端里（CLI 一个写法、HTTP 一个写法、Tk 壳再一个写法），
加第五个前端（Hana / DSH / agent 直连）就得再写一遍，且每写一遍都会悄悄分叉。
一张表 + 一个 `call()`，第五个前端零成本。

## 怎么用

```bash
# 列出全部动作（JSON）
PYTHONPATH=src python -m optiflow.commands list

# 看一个动作的规格（参数、类型、必填、返回）
PYTHONPATH=src python -m optiflow.commands show plan.summary

# 调用（值能当 JSON 解就当 JSON，否则当字符串）
PYTHONPATH=src python -m optiflow.commands call plan.summary \
    --dxf tests/fixtures/sample_room.dxf \
    --dxf_lum tests/fixtures/sample_lighting.dxf \
    --config tests/fixtures/sample_parse_config.json \
    --ceil_h 4.0

# 或整包给 JSON
PYTHONPATH=src python -m optiflow.commands call report.assemble \
    --params '{"package": "/abs/pkg.json", "criteria": "/abs/crit.json"}'
```

```python
from optiflow.commands import call, list_commands, get

call("plan.summary", {"dxf": "...", "config": "..."})   # 返回 dict
```

退出码：`0` 成功；`2` 失败（`{"ok": false, "error": "..."}` 打到 stdout，**错误里带可行动信息**）。

## 动作清单

| id | 组 | 做什么 | 必备参数 | 返回 |
|---|---|---|---|---|
| `plan.summary` | plan | 房间 DXF（＋灯具图＋配置）→ 摘要四数 ＋ **七项**完整性检查（六项并集＋轮廓点≥3）＋ 家具双口径/单主房 ＋ 校验分桶 | `dxf`, `config` | `{room_count, vertices_total, area_total_m2, furniture_candidates, furniture{count,adopted,excluded,excluded_ids,names}, main_room{id,name,points,area_m2,bbox_m,ceiling_h_m,luminaires{}}, luminaires_total, luminaires_by_kind, luminaires_by_shape, checks[]（七项）, checks_passed, validation{}}` |
| `plan.light_backcalc` | plan | 选灯反推：固定灯数 N（图纸灯位）＋目标照度（＋CU/MF/LPD 上限）→ 单灯光通下限、总光通量、功率天花板；目标不参与定盏数；**不排灯位、不推荐型号** | `area_m2`, `target_lux` | `{total_flux_lm, power_budget_w, per_lamp{count,flux_lm,flux_lm_min,power_w}, count_fixed, params_used, state, evidence}` |
| `ir.validate` | plan | IR 校验：jsonschema ＋ 七条业务规则 | `ir` | `{count, halt[], violations[]}` |
| `furniture.from_ir` | furniture | IR 家具记录 → 真机链四字段参数（`id/room_id/bbox/height_m`）；bbox 缺失从 polygon 算，room_id 空直接报错点名；口径只此一处 | `ir` | `{count, items[{id,room_id,bbox,height_m}]}` |
| `service.import_dxf` | plan | DXF 文件 → IR ＋ 完整性检查（读文件并转 base64） | `path` | `PlatformService.import_dxf` 的返回 |
| `report.assemble` | report | 结果包（＋判据表/价格）→ 七块 Markdown | `package` | `{markdown, chars}` |
| `report.metrics` | report | 六项指标板（**数据**，非 markdown）：实测/阈值/判定/出处；每行含 `evidence` 判据溯源（标准号/表号/条款号/双页码/条文原文，无判据或三者不全时 null），UGR 取最不利 | `package` | `{rows[], count}` |
| `report.render_docx` | report | Markdown → DOCX（需 pandoc；缺了明确报错） | `markdown`, `out` | `{docx, bytes}` |
| `service.import_dxf_b64` | plan | DXF 正文（base64）→ IR ＋ 完整性检查；**与 HTTP `/import-dxf` 同形** | `filename`, `content_base64` | 同 `import_dxf` |
| `report.assemble_from_pdf` | report | DIALux 报表 PDF → 抽数 → 七块报告；**与 HTTP `/assemble-report` 同形** | `report_pdf` | 同 `assemble_report_pdf` |
| `service.capabilities` | meta | 能力目录：本表 ＋ 适配器能力声明 | — | `{adapters[], commands[]}` |
| `workflow.start_parse` | workflow | 提交一次 DXF 解析：立刻返回 run_id，解析在后台跑，可取消 | `project_id`, `dxf` | `{run_id, status}` |
| `workflow.status` | workflow | 运行清单：阶段、状态、产物、确认快照、回执与事件 | `run_id` | `RunManifest` 的 JSON 形状 |
| `workflow.confirm` | workflow | 保存用户确认快照并进入 `confirmed`；改确认须开新运行 | `run_id` | `RunManifest` 的 JSON 形状 |
| `workflow.select` | workflow | 记录选灯快照（数量/型号/功率/CCT/Ra/IES 路径与哈希）；`layout_source=external` 时还带 `placements[]`（坐标/旋转/型号），外部给定灯位覆盖算法建议；任一两个灯位平面距离 <0.05 m 直接报重复坐标，不静默通过；后续阶段只认这一组 | `run_id`, `selection` | `RunManifest` 的 JSON 形状 |
| `workflow.mark_stale` | workflow | 按触发面标 stale：input/confirmation/criteria/luminaire；旧产物保留，delivered 撤 | `run_id`, `reason` | `RunManifest` 的 JSON 形状 |
| `workflow.cancel` | workflow | 请求取消；解析阶段在导入前后停下，确认门立即取消 | `run_id` | `RunManifest` 的 JSON 形状 |
| `workflow.list` | workflow | 列出运行（可按项目过滤），按最近更新排序 | — | `{runs[]}` |
| `workflow.artifact` | workflow | 按 `run_id + key` 取产物路径与哈希（只放行清单登记过的产物） | `run_id`, `key` | `{run_id, key, path, bytes, sha256}` |

## 约定

1. **参数类型白名单**：`str` / `int` / `float` / `bool` / `json` / `path` / `markdown`。
   `json` 类参数既可给已解析的对象，也可给数组（如 `images`），也可给 JSON 文件路径（本表替你读）。
   这三种形状在 MCP schema 里也如实写出（`object/array/string`），不让 schema 比实现窄。
2. **多给参数报错**：不认识的键**不静默忽略**，直接报「不认识参数，它认这些」。
3. **少给必填报错**：说清缺哪个、那是什么。
4. **失败抛异常**：库层不管用户界面（与 `plan_summary` 同一纪律）；壳负责把异常变成人话。
   报错必须带全「**哪个动作、哪个参数、该填什么**」——`CommandError` 一律 `ValueError` 系。
   读文件失败分两种，别混：**`json` 参数**在 `_read_json` 转成 `CommandError`（带路径）；
   **`path` 类参数**由各 handler 自己读，注册表层不代转（实测：`plan.summary` 给错 `config` 抛裸 `FileNotFoundError`）。
   两个出口各自兜：MCP 侧 `handle_message` 收 `OSError` → `isError`（不是 `-32603`）；
   HTTP 侧 `api.py` 只映射 `ValueError`，`OSError` 落 `except Exception` → **500**，而参数错本该是 400
   （已知欠债，不在 2026-10-30 这轮范围）。为何非收不可：裸 `OSError` 穿过 `tools/call` 的兜底会变成 JSON-RPC
   `-32603`，模型以为工具崩了而不是自己路径写错，于是放弃重试。
5. **路径由调用方给**：本表不做 cwd 猜测（`ParseConfig.from_json` 是裸 `read_text`，相对路径会踩空）。
6. **加新动作两步**：`commands.py` 登记一条 ＋ `tests/test_commands.py` 加一条（能调用、能报错）。

## 回执约定（`{ok, state, evidence}`）

凡是对外回话的动作（HTTP 端点、MCP 工具、CLI 的 `call`）统一三个键：

| 键 | 放什么 | 例 |
|---|---|---|
| `ok` | 成功/失败（失败另有 `message`/`error`，必须带可行动原因） | `true` |
| `state` | **关键中间量**：让上层不用解析正文就能判断（行数、房间数、灯位数、检查过几项、块数、字符数） | `{rows: 6, missing: []}` · `{room_count: 1, checks_passed: 6}` · `{blocks: 7, chars: 2845}` |
| `evidence` | **输入出处与产物**：路径、生成物位置（截图/PDF/DOCX/MD），供事后对账 | `{inputs: {package: "..."}, artifacts: {markdown: "..."}}` |

为什么：验收原本靠人眼看界面或解析正文；有了这三键，验收可以**读返回值**完成（storytold 的 `ui.inspect` 同思路）。
现状（2026-10-13）：Hana App 三条路由、独立桌面版三端点与浏览器侧指标板、OptiFlow 的 `/metrics` 类响应都已带 `state`/`evidence`；断言钉在
`optiflow-workbench-dev/route-integration.mjs`（三条路由各一条）。

## 运行清单（RunManifest，2026-11-24）

工作流的一次运行不再只靠 job 快照回答，而是一份 `runs/<run_id>/manifest.json`：

- **身份**：`run_id` / `project_id` / 原始 `input` / `input_fingerprint`；
- **确认**：`confirmations` / `confirmation_fingerprint`（改输入或改确认都要能识别成另一次运行）；
- **阶段**：`queued → parsed → confirmed → selected → inputs_ready → real_results → delivered`，只能向前，允许跳步；
- **状态**：`queued / running / done / failed / cancelled / interrupted`，与阶段正交；
- **选灯**：`selection{items[{count, sku, name, rated_power_w, cct_k, ra, ies_path, ies_sha256}], basis}` ＋ `selection_fingerprint`；后续 STF、落灯、报告只引这一组，不各自查库；
- **产物**：每条 `{key, path, bytes, sha256, source, step, stale, stale_reason}`；`source` 只允许 `input / estimated / dialux_report / report / delivery / other`。`estimated` 是算法预估，`dialux_report` 是唯一实测证据，`report` 是文档，`delivery` 是交付包；
- **交付闸门**：`delivered` 只能由非 stale 的 `dialux_report` 触发；`report_package` 的 `estimated_lux` 不得再叫 `actual_lux`；
- **stale 触发面**：`input_changed` 失效 input/estimated/dialux_report/report/delivery；`confirmation_changed` / `luminaire_changed` 失效 estimated/dialux_report/report/delivery；`criteria_changed` 失效 estimated/report/delivery（物理实测仍有效）。旧产物保留但标 stale，`delivered` 一律撤回；
- **回执**：外部动作（解析、真机、交付）的 `{action, ok, detail, raw}`，失败也留；
- **事件**：阶段、状态与 stale 变化的时间线，界面不用记两套。

下载只走 `workflow.artifact` / `GET /workflows/{run_id}/artifacts/{key}`：调用方给 key，路径由清单决定；文件被换过（哈希不符）宁可不发。重启时上一个进程留下的 `queued/running` 一律标 `interrupted`，不装还能轮询。

## 外部注册（`register()`）

平台**不依赖任何壳**（依赖方向 app → 平台），但"动作只定义一次"要求壳把自己的步骤也放进同一张表。于是平台只给口子：

```python
from optiflow.commands import Command, Param, register

register(Command(id="dialux.parse", handler=..., group="dialux",
                 description="…", returns="…",
                 params=(Param("dxf", "path"), Param("out", "path"))))
```

- 登记后 `list_commands()` / CLI / `GET /commands` / 两侧壳**同一张表**都能看到并派发；
- 默认**不许覆盖**已有 id（防手滑换实现），要换显式 `replace=True`；
- 用途实例：
  - 2026-10-13：Windows 侧 `optiflow-app` 壳启动登记真机链四步
    （`dialux.parse` / `dialux.overlay` / `dialux.inputs` / `dialux.one_shot`）；
  - 2026-10-18（队列 E 阶段1）：同壳登记真机 UIA 五动作
    `dialux.real.import_stf` / `place_luminaires` / `place_furniture` / `ugr` / `export_report`
    ——经 dialux-compiler `scripts/real_action.py` 子进程执行（真相源留 dc，不收编）；
    非 Windows 调用拿人话守卫；进度走壳内 `set_step_sink` 侧信道（**参数契约不变**）。
    本节是外部注册的记录处；静态清单仍只列平台自登记动作。

## 真机前置条件（`dialux.real.*`，2026-10-28 真机实测定）

这四条是**真机实测**逼出来的约束，实现落在 Windows 侧 runner（真相源 dc），
本表只定契约，改动前先投一行短知会：

1. **`import_stf` 前置：空项目**。已含结果档案（真灯/计算点）的项目里导入必崩
   （DIALux 保存时重载 ResultsArchive 与几何对不上，SEHException）。
   实现二选一：导入前清结果档案；或清不掉时跳过保存并如实报「未保存」。
2. **保存永远另存，不覆盖当前项目文件**。10-28 实测 `save` 把 5.77 MB 的
   28 盏真灯项目覆盖成 0.09 MB 空壳。另存命名 `<原名>_imported_<yyyymmddHHMM>.evo`，
   或调用方显式传目标路径；`save` 步骤禁用「覆盖当前文件」语义。
3. **`ugr` 前置：项目里必须有真灯**。28 个占位符下 UGR 挂死 >10 分钟（占位符无
   配光分布，DIALux 算不出）。`run_ugr` 入口检查灯具类型，占位符直接报错
   「先换真灯再算 UGR」，不进计算。
4. **家具四字段口径以 `furniture.from_ir` 为准**。IR 家具缺 `room_id/bbox` 是
   接口断点（10-28 现场手拼）。任何前端要家具参数先过它，不许自己拼 bbox。

## 待收编（有意留白，不代表遗漏）

| 动作 | 为什么还没进来 | 收编前提 |
|---|---|---|
| `pipeline.submit` / `.status` / `.result` / `.cancel` | 要一个 `PlatformService` 实例。**已定：注册表内惰性单例**（`commands._service()`，要换输出根就清掉它）；但 job 类动作带异步生命周期，收编要先定「job 归谁看」 | 定下 job 归属（HTTP 侧已有 `/jobs`，MCP 侧已有 `optiflow_job_*`） |
| ~~`report.assemble_pdf`~~ | **已收编**为 `report.assemble_from_pdf`（2026-10-13） | — |
| 真机链老五件（出 STF / 驱动 DIALux / 截图核对 / 抽数出报告 / 一条龙） | 已大半以**壳侧登记**落地（2026-10-13 四步；2026-10-18 阶段1 再加 `dialux.real.*` 五动作经 dc runner 子进程）；实现本体仍在 **dialux-compiler** 仓 | **不打算收编**：真相源留 dc，平台只认动作表（跨仓子进程已是终态） |
| 指标板（六项）的**单一实现** | JS 侧已有 `metrics.js`、Python 侧已有 `report_assembler`；**跨语言一致性断言已落地**（`scripts/metrics_parity.mjs`，24 格全同：6 行 × 4 列、带/不带判据表两组；2026-10-24 回流为 POSIX/Windows 双通） | 若要再收成一处，得先决定 JS 那份是否退化成「只有渲染」 |

## 与其他前端的关系（现状 → 目标）

| 前端 | 现状 | 目标 |
|---|---|---|
| `api.py`（HTTP） | 自己写路由 ＋ 直接调 service | 路由层只做「解析请求 → `call(id, params)` → 包装响应」 |
| `mcp.py` | 自己列工具 | 工具表由 `list_commands()` 生成 |
| `plan_summary` / `report_assembler` 的 `-m` CLI | 各自的 argparse | 保留（它们是"能单跑"的优点），但内部走同一 handler |
| 独立桌面版 / Hana App | 各自三个 HTTP 端点 | 同样查表派发；真机链动作进来后，两端点变多点 |

## 变更记录

- 2026-10-13：首版。登记 6 个纯函数动作；`service.*` 与真机链动作留待收编。
- 2026-10-13（M2.5）：补 2 个与 HTTP 端点同形的动作（共 8 个）；`api.py` 的 `/import-dxf`、`/assemble-report` 改走 `call()`（HTTP 契约不变，`tests/test_api.py` 50 项全绿）；`mcp.py` 的工具表由本表**生成**（不再手写第二份）；新增「回执约定」一节。
  同日由跨语言一致性断言抓出并修掉一处口径措辞差（无判据时：`—` → `—（标准未规定）`，与 JS 侧逐字一致）。
- 2026-10-16：新增 `plan.light_backcalc`（选灯反推尺子）：利用系数法反推总光通量/功率天花板/单灯区间，纯函数＋测试；两条护栏（不排灯位、不推荐型号）写进 description。清单同时补上此前漏列的 `report.metrics`（动作 2026-10-13 已登记，清单当时未同步）。
- 2026-10-28：新增 `furniture.from_ir`（真机发现 C 的接口断点：IR 家具缺 room_id/bbox）；新增「真机前置条件」四节（空项目导入 / 另存不覆盖 / UGR 真灯前置 / 家具口径单源），对应真机实测两崩一挂一断点。
- 2026-10-28（判据溯源）：`report.metrics` 每行增 `evidence{standard,table,clause,page_pdf,page_print,quote,status}` —— 判据表每条规则补 `clause`（条款号）与 `quote`（校对后的条文正文），报告「对标国标」段随之多一节「依据原文」（同条款去重）。三者（standard/table/clause）缺一即整条 evidence 为 null；无判据表时也为 null。两壳 `metrics.js` 同口径，跨语言断言扩到证据列（6 行 × 7 列全同）。
- 2026-10-18（队列 E 阶段1）：壳侧新增 `dialux.real.*` 五动作（`app_real.py` 经 `register()` 登记，self-check 动作 14 → 19）：子进程走 dc `scripts/real_action.py`（JSONL step/receipt 契约），非 Windows 与缺仓两道人话守卫，进度走 `set_step_sink` 侧信道（参数与回执 shape 不变）；本静态清单仍只列平台自登记的 10 个，外部注册详见上节。
- 2026-11-25（灯数图纸化）：壳侧新增第六个真机动作 `dialux.real.replace_luminaires`（`app_real.py`，self-check 动作 19 → 20）；dc `real_action.py` 增 `replace_luminaires` 通道，走 UIA 的 `StartChangePrototype* → ExecutePrototypeChange`，保留已有灯位坐标/朝向/数量，只换 IES。
- 2026-10-30（P0，AWS 工具判据体检）：① `_read_json` / `_coerce` 报错带全动作＋参数＋填法，`FileNotFoundError` / 其余 `OSError` 转 `CommandError`，不再升级成 MCP `-32603`；② `Param` 新增 `enum` 字段，MCP schema 带出 `default` 与 `enum`（只进 schema，`spec()` 键集不变，对外形状零改动）；`plan.select_luminaire` / `report.assemble*` 三个已声明的默认值首次真发得出去；③ `json` 类型由 `object` 收成 `object/array/string`（全仓 12 个 `json` 参数逐个机检一致）。分支 `fix/toolshed-param-and-schema`，审计全文见 `optiflow-app/注册表判据体检_AWS工具判据_v0.1.md`。
- 2026-11-24（五阶段阶段 A 第一段）：新增 `workflow.*` 八个动作与 `RunManifest` 落盘（`runs/<run_id>/manifest.json`）；解析进入后台工作流，支持解析中取消、确认门、选灯快照、stale 触发面、产物哈希白名单；`delivered` 只认非 stale 的 `dialux_report`。`report_package` v1 的 `actual_lux` 收口为 `estimated_lux` ＋ `value_source=estimated`。新增 `tests/test_run_manifest.py` / `test_workflow.py` / `test_api_workflow.py` / `test_e2e_20261029_counterexample.py`。
- 2026-11-25（灯数由图纸决定）：`plan.light_backcalc` 的 `count` 语义收成「图纸固定 N」；`per_lamp.flux_lm` / `flux_lm_min` 是达标所需单灯光通下限，`count_fixed` 明确标出。`plan.select_luminaire` 仍要求 count，不用面积反算。新增 `test_fixed_count_does_not_change_with_target` / `test_fixed_count_keeps_n_and_only_moves_per_lamp_flux`。
- 2026-12-08（手写 MCP 层已删除）：`optiflow_*` 七个手写工具随 MCP 换官方 SDK 一并删除，工具表改为 `commands.COMMANDS` **运行时派生**（今天 23 个，`tools/list` 即真相）。下方 2026-10-30 记账里提到的「手写层 `optiflow_plan_lighting` 13 个参数」**已不存在**，参数门槛现看 `plan.select_luminaire`；该条历史记录保留原样，不改写。
- 2026-10-30（未改，记账）：`plan.select_luminaire` 10 个参数已过 AWS 的「八个」门槛（手写层 `optiflow_plan_lighting` 13 个），留待拆分；`report.assemble_from_pdf` 的 `criteria` / `criteria_path` 同义二选一列 P1。**另三件已知欠债**：
  - **enum 只通了管道，零动作声明**（实测 `Param.enum` 用得上的参数 = 0）：`pipeline` 仍是自由字符串，`get_pipeline` 那边已经写好了「可用: [...]」的报错却没接上 schema。接上是 P1 的一行活。
  - **HTTP 侧 `path` 参数缺文件回 500 而非 400**（见约定 4）；MCP 侧不受影响。
  - **`report.assemble_from_pdf` 的 PDF 守卫消息不带动作/参数名**（裸 `ValueError('报表 PDF 不存在：xxx')`），与约定 4 的「三要素」差一截。
