# 变更记录

> 版本号以 `CHANGELOG.md` 顶部为准；只有合入 `main` 时才对外发版。
> 口径：PATCH 只修 bug，MINOR 加能力（旧产物照读），MAJOR 断兼容。

## v1.15.1 (2026-12-30)
- **纯标准库 MCP stdio 回落与打包态 `ai_connect`（`src/optiflow/mcp.py`、`src/optiflow/ai_connect.py`）**：
  - 未安装 `mcp` / `anyio`（如独立打包 `GuangshuBackend.exe`）时自动回落至纯标准库 JSON-RPC 2.0 stdio 循环，完整支持 `initialize` / `ping` / `tools/list` / `tools/call`；
  - `ai_connect` 在打包态自动生成 `guangshu.cmd mcp --transport stdio` / `guangshu.cmd describe` 等可执行配置，不再输出不可用的 `GuangshuBackend.exe -m optiflow.mcp`；
  - 移除硬编码开发机路径、防护浅路径 `IndexError`、严格遵循显式 `GUANGSHU_SHELL_DIR`、修复假值非字典参数绕过校验及 `code` 保护。
- **家具目录、报告组装、提案差异与 LLM 预设加固（`furniture_catalog.py`、`report_assembler.py`、`proposals.py`、`llm_client.py`）**：
  - 办公桌排除工业 `Werkbaenke`（仅在显式工作台关键词时启用），保留显式高度并修复 `dims_m[2]=0` 遮蔽与空目录异常，仅对正交对称桌做 90° 本地轴对齐（不篡改沙发/椅子/柜子显式朝向与非正交角度）；
  - 报告组装器收紧标称色温识别（消除流明/寿命/IP/双色温误报），防护 `bool`/`NaN` 目标值，补齐多工作面逐面 PDF 预设目标回退并对齐第 4 节说明；
  - 提案冲突 diff 正确呈现标量↔字典变更、跳过空字典并修正 `forced_override` 与 `base_checksum` 口径；云端模型预设缺失 API key 时保持 `configured=False`。

## v1.15.0 (2026-12-30)
- **LLM 预设配置表与照明工程术语表注入（`src/optiflow/llm_client.py`、`src/optiflow/assistant_chat.py`）**：
  - 新增 `LLM_PRESETS` 7 组预设（`magpie` 本地 Magpie 网关、`deepseek`、`qwen`、`openai`、`gemini`、`ollama`、`custom`）与 `get_llm_preset()`，`resolve_llm_config()` 支持按 `preset` 填充默认端点与模型，同时维持离线默认不外发与回环地址 `ProxyHandler({})` 清代理护栏；
  - 新增 `LIGHTING_GLOSSARY`（覆盖 `Eav` / `U0` / `LPD` / `UGR` / `C0` / `DALI` / `CRI/Ra` / `CCT` / `MF` / `IES` / `STF` / `GB/T 50034-2024` / `S/Hm`）与 `get_lighting_glossary_prompt()`，并注入 `assistant_chat._SYSTEM_PROMPT`。
- **提案冲突并排差异与强行覆盖采纳（`src/optiflow/proposals.py`、`src/optiflow/api.py`）**：
  - 增强 `StaleConflictError` 携带 `current_state`、`proposal_patch`、`diff_rows`（每行 `{field, current, proposed}`）、`base_checksum`、`current_checksum` 与 `to_dict()`；
  - `ProposalStore.accept_proposal(...)` 新增可选 `force_override: bool = False`，开启时允许将过期/待审提案叠加至当前槽位并记录 `forced_override=True` 与 `overridden_from_rev`，可无缝配合 `undo_slot` 回滚；默认 `False` 保持既有 `409 STALE_CONFLICT` 语义 100% 不变。
- **MCP 工具失败双保险契约（`src/optiflow/mcp.py`、`tests/test_v21_platform.py`）**：
  - 新增零外部依赖辅助函数 `build_tool_error_payload()` 与 `format_tool_result_dict()`；`call_tool()` 全部失败路径（含未知工具、入参错误、命令异常与返回 `{"ok": False, ...}` 的软失败）统一返回结构化 JSON `{"ok": False, "error": ...}` 与 MCP 协议 `isError=True`，避免外部 AI Agent 将报错误判为成功。

## v1.14.0 — 2026-12-30
- **协作外壳 Phase 1–3（`src/optiflow/{event_bus,run_assets,human_auth,proposals,ai_connect}.py`、`workflow.py`、`api.py`、`shell.py`、`web/index.html`、`SKILL.md`、`tests/test_collab_*.py`）**：
  - **Phase 1（事件流与资产隔离）**：新增纯标准库 `EventBus`（`<state_root>/runs/events.jsonl` 与按 `run_id` 镜像，重启续接单调 `seq`，输出 SSE `text/event-stream`）与 `RunAssetStore`（`runs/<run_id>/assets/` 强隔离 + 原子写 `assets_manifest.json` + 白名单路径解析防穿越 + `images_dict_for_report`），并在 `WorkflowService` 自动发射 `workflow.{created,stage,status,receipt}` 事件。
  - **Phase 2（人类审批防伪边界与分槽位提案队列）**：新增 `HumanApprovalGuard`（内存随机签发 `HttpOnly; SameSite=Strict` Cookie + `X-OptiFlow-Human-Token` CSRF Header + 回环 `Host`/`Origin`/`Referer` 校验，忽略请求体 `caller`，递归脱敏 `sanitize_settings`）；新增 `ProposalStore`（按 `slot_key` / `room:{room_id}` / `proposal:{id}` 分槽位隔离，`PROPOSE_ONLY` 提案、`rN` 乐观锁 `409 STALE_CONFLICT` 与一键 `undo_slot` 回滚）。
  - **Phase 3（动态 AI 接入与随仓 SKILL.md）**：新增 `ai_connect.py`（实时派生自 `commands.COMMANDS` 与 `mcp._derived_tools()`，内置无 `mcp` 环境的纯标准库 Schema 兜底，收紧 `READ_ONLY_PREFIXES = ("readonly.",)` 且未登记命令 fail-closed）与 `SKILL.md`。
  - **HTTP/Web 集成与安全加固**：`api.py` 兼容全部既有路由，新增 `/api/events`、`/api/runs/{run_id}/assets[/{key}]`、`/api/proposals[/{id}/accept|/{id}/reject|/undo]`、`/api/settings`（人类鉴权 + 脱敏）、`/api/ai-connect`、`/api/commands/call`（非只读强制人类鉴权），`401` 前先排空请求体，内联 SVG 附加 `X-Content-Type-Options: nosniff` 与 `Content-Security-Policy: sandbox`，`server.shutdown()` 前置位 `shutdown_event` 优雅结束 SSE；`web/index.html` 升级为 3 页签（「设计工作台」默认展开保既有 ID、「实时流 & 提案队列」、「AI 接入与调试」），零 CDN / 零 npm 依赖。

## v1.13.0 — 2026-12-23
- **原生 Google Gemini Interactions API 与多模态统一对话助手（`src/optiflow/llm_client.py`、`src/optiflow/vision_review.py`、`src/optiflow/assistant_chat.py`、`tests/test_gemini_interactions.py`）**：
  - `llm_client.py` 新增 `provider="gemini"` 与 `chat_multimodal_json()`（默认 `gemini-helium`，支持 `gemini-4-neon` / `gemini-4-carbon` 与 `thinking_level`）；已装 `google-genai` SDK 优先，未装时走纯标准库 `urllib.request` 调用 `POST /v1/interactions`（`x-goog-api-key` + `Api-Revision: 2026-05-20`），`probe_llm()` 支持 `GET /v1/models` 且错误日志对密钥脱敏；默认未显式指定时保持 `openai_compat` 离线态避免宿主机环境变量污染测试。
  - 新增 `vision_review.py` 支持多模态图像/PDF 照明视觉审图（结构化 JSON Schema、`thinking_level="low"`、60s 超时、`previous_interaction_id` 多轮追问、白名单动作过滤与离线数值核查兜底）。
  - 新增 `assistant_chat.py` 提供统一对话入口，自动融合 GB/T 50034-2024 检索、运行数值上下文、多模态图片/PDF 与受控 diff 建议，无模型或远端失败时自动回退离线确定性引导回复。

## v1.12.2 — 2026-12-21
- **P0 灯具身份链逐原型对账（`src/optiflow/adapters/dialux/evo_container.py`、`tests/test_evo_container.py`）**：
  - `verify_evo_against_plan` 支持按同 run `lamp_plan.json` 逐原型核对型号/名称、数量与配光文件名（缺原型、多原型、错数量、错型号、错配光文件均 fail-closed）；
  - 诚实标注 `ies_bytes_verified=False`（容器不证明 IES 字节内容，IES SHA-256 由外部文件核对）。

## v1.12.1 — 2026-12-15
- **修复 3D 家具坐标偏移、四向靠墙朝向、ACIS 变换尺寸与 `039` 桌子误判（`src/optiflow/_m3d_geom.py`、`src/optiflow/furniture_catalog.py`、`tests/test_furniture_catalog_3tier.py`）**：
  - 提取 171 条室内 `.m3d` 经 ACIS `transform` 后的真实局部尺寸与质心相对局部原点偏移表（`_m3d_geom.py`），修正 `Tisch_P4+P1.m3d` 等 3 款 Graphis 桌因未应用 ACIS 90° 旋转导致的 X/Y 互换与朝向反差；
  - 新增质心偏移补偿坐标 `placement_pos_m`（与 `pivot_frac_xy`），解决 93/171 款非居中 `.m3d`（含全部 35 款 `Regale`/`Schraenke` 柜架与 `Tisch_P4+P1`）直接传 `center_m` 导致的半身穿墙/移位；
  - 新增 `wall_facing_rotation_z()` 依据房间轮廓最近墙体判定单面柜 `0°/90°/180°/270°` 朝向房间内侧；
  - `_infer_category()` 为旧短号 `039` 白板兜底增加 `short_side <= 0.25` 约束，避免 `1.40 × 0.75 m` 办公桌被误分类为白板。

## v1.12.0 — 2026-12-15
- **3D 家具 494 条内置库与 `3tier-v1` 三档落位规划（`src/optiflow/furniture_catalog.py`、`tests/test_furniture_catalog_3tier.py`）**：
  - 内嵌 `DIALux家具库清单_20261007.csv` 全量 494 条实测包围盒与 DIALux evo 14.0 对象目录精确 `(ui_category, ui_name)`（494/494，SHA-256 `bb13bd4c280d655f31973b3ebdbd81c64907460a9b73b1023f162a6c997cba1e`），未指定外置路径且磁盘无 CSV 时自动回落 `catalog_source="builtin"`（打包版离线可用），显式缺失路径仍诚实回落 `geometry_heuristic`；
  - `match_furniture_item()` 与 `plan_furniture_from_ir()` 向后兼容输出 `schema_version="3tier-v1"` 三档方案（B 内置库优先 → A `.3ds` 导入兜底 → Cuboid 兜底），新增顶层 `by_tier` 与逐件 `tier`/`placement_mode`/`fallback_chain`/`catalog_entry`/`model_3ds_path`/`center_m`/`rotation_z_deg`/`target_dims_m`/`tier_reason`；补齐 5 项三档回归单测（`861 passed, 10 skipped`）。

## v1.11.0 — 2026-12-15
- **`.evo` 原型盏数与可读名解析（`src/optiflow/adapters/dialux/evo_container.py`）**：通过 `RelDefinesByPrototype` 解析每个 `LuminairePrototype` 关联的 `element_count`、可读 `display_name` 与换型用 `source_key`（区分 `Placeholder` 与 `RealProduct`），为已有 `.evo` 原地换型提供准确原型对照依据；补齐 `tests/test_evo_container.py` 单测与真实 `.evo` 对账。

## v1.10.1 — 2026-12-15
- **打包版 `win32gui` 缺失防护（`src/executor/uia/driver.py`）**：`cancel_file_dialogs()` 改用 `try/except ImportError` 降级跳过，与 `blocking_dialogs()` 口径一致，避免独立打包环境无 `pywin32` 时崩溃；增补 `tests/test_uia_driver_win32gui.py` 回归测试。

## v1.10.0 — 2026-12-14
- **对标压缩量化基准与真机前收口（`tests/test_v1100_compound_benchmark.py`）**：
  - 构造「过照超 LPD + 非对称 C0 错向 + 暗区 S/Hm 失衡」三故障复合场景与「倾角失调 + 过照超 LPD」复合场景，实测 `diagnose → self_correct` 均在 `<= 3` 轮、`< 500 ms` 内自动收敛（分别实测 `2` 轮 `28.9 ms` 与 `3` 轮 `~217 ms`），且不可达欠照对照组仍在 `<= 3` 轮止停并转 L2，绝不伪造收敛；
  - 真机坐席 UGR 观察点落点与 `>= 20` 房 Oracle 盲测校准继续如实保留在 `BLOCKED.md`（B-13）待桌面复验，绝不提前标 `v2.0.0`。

## v1.9.0 — 2026-12-14
- 配合 `optiflow-app v1.9.0` 完成纯前端零依赖 Canvas 2.5D/3D 空间轴测预览（`GET /api/meta/scene3d` 消费 `OptiFlow` `evaluate_ies_field` 热力网格与 `tilt_deg` 参数，平台内核无额外变更）。

## v1.8.0 — 2026-12-14
- **跨角色多品牌混配 + 倾角 Tilt / DALI 联合优化（`algo/uniformity.py`、`algo/photometry_eval.py`、`algo/tilt_role_opt.py`、`meta_strategy.py`、`self_correct.py`）**：
  - `PhotoFixture` 与三维光度引擎向后兼容支持 `tilt_deg`（默认 `0.0`）与 `role`（`general`/`main`/`task_fill`/`wall_wash`），纯 stdlib + NumPy 向量化实现倾角光强与垂直墙面照度预估；
  - 新增 `assign_roles_and_mix_brands()` 与 `optimize_tilt_and_dimming()`，支持同一空间按「主照明 / 桌周补光 / 洗墙垂直照度」角色混配多品牌原厂 IES 并联合求解 `(tilt_deg, dimming)`，全字段带 `predicted_` 前缀。

## v1.7.1 — 2026-12-14
- **清零 B-14（`BLOCKED.md`）**：配合 `optiflow-app v1.7.1` 在 `standalone/app_http.py` 补齐 `Handler.do_DELETE` 鉴权与 `dispatch_delete` 转发并经真实 HTTP `DELETE /api/meta/lessons?id=...` 端到端单测验证，标记 B-14 已闭环。

## v1.7.0 — 2026-12-14
- **Oracle 校准误差带两档门禁联动（`illuminance_calibration.py`、`scripts/calibrate_oracle.py`）**：新增 `build_calibration_band()` 与校准脚本 `calibration_band` 输出；未满足 `>= 20` 独立去重房型与盲测门槛时维持 `uncalibrated_relative_ranking_only`，仅作相对排名提示，绝不越级标 `v2.0.0`。

## v1.6.0 — 2026-12-14

配合 `optiflow-app v1.6.0` 完成三大黄金决策门（Gate 1/2/3）与经验账本全链路协同界面与终审实测门禁接线（平台算法核心无结构性变更，全量门禁零回退）。

## v1.5.0 — 2026-12-14

与 `optiflow-app v1.5.0` 同批落地元认知 M5 跨项目经验账本（`optiflow.lessons_memory`）。

### 主要变化

- **跨项目经验账本（`BASE/memory/lessons_ledger.json`）**：纯 JSON 原子读写，按 `room_type` / `lamp_model` / `ies_sha256` / `ceiling_type` 做确定性标签匹配；支持置顶/忽略/删除，恒标 `advisory_only=True, hard_filter=False`，绝不写入仓库目录。

## v1.4.0 — 2026-12-14

与 `optiflow-app v1.4.0` 同批落地元认知 M3b 有界自纠偏状态机（`optiflow.self_correct`）。

### 主要变化

- **有界状态机（`MAX_ROUNDS=3`）**：依物理归因执行 L1 局部纠偏（DALI 调光、非对称配光 C0 旋转 90°、满功率恢复）；连续 2 轮综合代价改善 `< 2%` 或满 3 轮未达标即强制止停并生成 L2 跃迁方案（`escalated_to_l2=True`），零死循环。
- **不越权铁律**：全程内存迭代，恒返回 `applied=False, requires_confirmation=True`，绝不覆写磁盘已确认产物。

## v1.3.0 — 2026-12-14

与 `optiflow-app v1.3.0` 同批落地元认知 M3a 确定性物理归因诊断器（`optiflow.physics_diagnoser`）。

### 主要变化

- **6 类确定性物理故障码**：`under_illuminated_global`、`over_illuminated_lpd_fail`、`low_uniformity_sh_ratio`（含 S/Hm 与暗点坐标）、`low_uniformity_orientation`（非对称配光旋转 90° 快试对比 `U₀`）、`ugr_risk_high_angle`（45°–85°/65°–85° 高仰角光强占比）与 `sim_vs_predicted_drift`（DIALux 实测漂移）。
- **验证**：6 类典型不良布灯夹具单测 6/6 精准命中。

## v1.2.0 — 2026-12-14

与 `optiflow-app v1.2.0` 同批落地元认知 M2 元策略调度器（`optiflow.meta_strategy`）：4 套场景策略画像 + Tier 0（流明法 `< 2 ms`）→ Tier 1（IES + DALI Pareto 非支配前沿）→ Tier 2（DIALux 终审就绪门）算力分层路由。

### 主要变化

- **四套场景策略画像**：`precision_functional`、`general_office`、`accent_commercial`、`energy_strict`，依据空间语义自动匹配并支持人工覆盖，对同一房间产出差异化 Pareto 推荐。
- **算力分层基准与防误导**：全部进程内算力结果带 `predicted_` 前缀、保持 `requires_confirmation=True` 与 `uncalibrated_relative_ranking_only`。

## v1.1.0 — 2026-12-14

与 `optiflow-app v1.1.0` 同批落地元认知 M1（输入假设三态审计）与 M4（4 维 What-If 敏感性扫描、淘汰账本与 LLM 数值防篡改校核闸），100% 离线确定性可跑（纯标准库 + NumPy）。

### 主要变化

- **输入假设三态审计（`optiflow.assumptions`）**：区分 `known_from_source` / `assumed_with_default` / `must_ask`，显式挂牌默认层高/工作面/反射比/MF/预算等级，未解决 `eval_plan=ask`、低置信用途或灯具映射冲突时拦截自动优化，并附带物理误差边界声明。
- **What-If 敏感性与防篡改闸（`optiflow.sensitivity`）**：4 维扰动扫描（反射比/MF/挂高 Z/DALI 调光裕量）实测 `< 150 ms`，全字段带 `predicted_` 前缀；内置 `build_rejection_ledger` 与 `verify_explanation_numbers`（发现大模型输出数值与上游不一致时立即拦截回退确定性模板）。

## v1.0.0 — 2026-12-14

与 `optiflow-app v1.0.0` 同批完成 Phase 7 终极大升级：接入 OpenAI 兼容大模型客户端、空间/家具语义识别、受控对话改参 diff 预览与 GB/T 50034-2024 条文 RAG 检索（无模型配置时 100% 离线确定性自足）。

### 主要变化

- **OpenAI 兼容网关客户端（`optiflow.llm_client`）**：纯 Python stdlib 实现，支持本机 Magpie（`127.0.0.1:3425`）与任意 OpenAI 兼容接口（访问回环地址显式绕过系统代理）；未配置或不可达时安全返回 `llm_unconfigured` / `llm_unreachable`。
- **图纸空间与家具语义用途辅助识别（`optiflow.purpose_infer`）**：接通 `plan_summary.evaluation_mode` 与 `PURPOSE_MODES`，输出视频会议室 `750 lx` / 会议室 `300 lx` / 模糊圆桌候选与置信度；置信度 `< 0.70` 强制保持 `ask`，全量带 `requires_confirmation=True` 不自动落盘。
- **受控对话式改参（`optiflow.intent_actions`）**：将自然语言指令解析为白名单动作 JSON 与 `before -> after` 参数 diff 预览（`dry_run=True`），拦截越界写文件动作。
- **GB/T 50034-2024 条文 RAG 精确检索（`optiflow.gb_rag`）**：内置经扫描版 PDF 核验的表 4.1.4 / 4.2.1 / 4.3.1 / 5.1.2 / 5.3.2 / 5.3.8 / 6.3.5 / 6.3.15 条文索引并兼容本地 `clauses.json`，每条带准确 PDF 页码与印刷页码溯源及一键套用判据载荷。
- **验证基线（2026-12-14）**：新增 `tests/test_v100_llm_modules.py`（4 条）；`cross_parser_parity.py` 4/4 逐字一致；全量 `pytest -q` 实测 `838 passed, 10 skipped`。

## v0.15.0 — 2026-12-14

与 `optiflow-app v0.15.0` 同批发布，新增 A1 进程内 IES 评估器 vs DIALux Oracle 批量校准与诚实门禁脚本。

### 主要变化

- **A1 Oracle 校准与 20 房/盲测硬门禁（`scripts/calibrate_oracle.py`）**：支持加载标注清单或自动扫描存档 runs 目录（`report.json` + `ir.json` + `lamp_plan.json`），按房间轮廓+灯数指纹去重统计独立房型数，仅在 `n_distinct_rooms >= 20` 且 `n_blind_distinct_rooms >= 4` 且盲测合格率 `>= 0.90` 时才允许标记 `calibrated = True`，否则固定保持 `uncalibrated_relative_ranking_only`。
- **实存真机对账基线（`docs/oracle_calibration_report_20261214.json`）**：对 4 份历史真机报告对账（全采用实测 IES，预测 784.8 lx 直接照度 vs DIALux 互反射 908.0 lx，因仅 1 种独立房型 `1 < 20` 诚实保持未标定）。
- **单测与跨仓同图**：新增 `tests/test_oracle_calibration.py`（4 条）；`cross_parser_parity.py` 4/4 逐字一致；全量 `pytest -q` 实测 `834 passed, 10 skipped`（2026-12-14）。

## v0.13.0 — 2026-12-14

与 `optiflow-app v0.13.0` 同批发布，新增 `.evo` 家具检测分流、494 条外置家具库匹配与多组灯位 Top-K 快速选灯。

### 主要变化

- **`.evo` STEP 家具计数（`optiflow.adapters.dialux.evo_container`）**：`inspect_evo_container()` 新增 `FurnitureElement` / `FurniturePrototype` 统计与 `furniture_count` / `has_furniture` / `has_room` 字段，供场景三态分流。
- **外置家具库匹配（`optiflow.furniture_catalog`）**：新建家具目录匹配器，按 `explicit` → `GUANGSHU_FURNITURE_CATALOG` → 外置 494 条 CSV（附 `catalog_sha256`）匹配类别与合理高度，缺失 CSV 时退回 `geometry_heuristic`，保留 208 图纸 bbox 指纹门禁。
- **Top-K 快速选灯（`optiflow.algo.photometry_eval`）**：新增 `recommend_lamp_plans()` 多组灯位线性叠加筛选并补全空灯库守卫；输出严格带 `predicted_` 前缀与 `uncalibrated_relative_ranking_only` 标定状态。
- **边界单测与跨仓同图**：新增 `evo_container`、`furniture_catalog`、`photometry_eval` 边界用例；`cross_parser_parity.py` 4/4 逐字一致；全量 `pytest -q` 实测 `830 passed, 10 skipped`（2026-12-14）。

## v0.12.0 — 2026-12-14

与 `optiflow-app v0.12.0` 同批发布，新增在线灯具网关（`lampgate` P0）及同色标等照度看板支持。

### 主要变化

- **在线灯具网关 P0（`optiflow.lampgate`）**：落地 `LocalAdapter`、`IesLibraryAdapter`（含 `ieslibrary.com` TYPO3 `cHash` HTML 中转页两跳取件与 `Referer` 校验）与 `ExaWebAdapter` P1 hook；内置域名白名单、单次批取上限（3 件 / 10 MB）、LM-63 魔术头校验与包外内容寻址缓存；`kind=point` 筛选兼容 `panel` 与 `downlight`。
- **同色标等照度对比支持（`optiflow.viz`）**：`render_isolux_svg` 新增可选固定色标参数 `vmin` / `vmax`，供 DALI 调光前后在同一亮度刻度下直观对比色彩变化。
- **测试基线**：全量 `pytest -q` 实测 `812 passed, 10 skipped`（2026-12-14）。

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
