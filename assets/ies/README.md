# 内置灯库（assets/ies）

26 份厂商实测配光 + 一份索引 `lamp_library.json`。这是 `optiflow.lamp_library`
的**默认数据源**：不设任何环境变量，选灯链就能用（环境变量 `GUANGSHU_LAMP_LIB`
仍可覆盖；设成 `off` 表示明确关闭）。

## 为什么在这里

之前选灯链是「代码完整、数据为零」：机器上没有一份 .ies，`GUANGSHU_LAMP_LIB`
没人设，于是 `load_lamp_library()` 永远返回「未接入」，界面点了什么都不发生。
现在默认路径指向本目录，链路自带数据。

## 覆盖范围（中国办公室场景）

| 类别 | 数量 | 说明 |
|---|---:|---|
| panel（面板灯，含 300×1200 与 600×600） | 16 | OPPLE Re295 / Sq595 / Re298 家族 |
| linear（线性灯 / 支架 / 三防 / 线槽） | 7 | OPPLE Lima / Trunking / PanelSp / Waterproof，NVC NLI496 |
| downlight（筒灯） | 3 | OPPLE Rd150 / R200 |

色温分布：4000K 17 份、6500K 3 份、3000K 2 份、型号未标色温 4 份（NVC NPN 系列，
原厂文件即如此，索引里 `cct_k=null`，**没有猜**）。

## 逐字段的来源

| 字段 | 来源 | 缺失时 |
|---|---|---|
| `power_w` | 厂商型号命名（如 `-30W-`，型号即规格书编号） | `null` |
| `cct_k` | 同上（只认 2700/3000/3500/4000/4500/5000/5700/6500 真实档位） | `null` |
| `flux_lm` | **只填厂商资料写明的额定光通量** | 本库**全部为 `null`**：手头没有额定值，不编 |
| `flux_lm_photometric` | 由 IES candela 分布积分 `Φ=∫I(θ,φ)sinθ dθ dφ` | `null` |
| `beam_angle_deg` | IES 半峰全宽（公式见下） | `null`（一路不落半峰的漫射配光） |
| `cri` | 需厂商规格书 | 本库**全部为 `null`** |
| `source_url` / `fetched_at` | 取件地址与日期 | — |

**`beam_angle_deg` 的口径（写死，避免和别的叫法混淆）**：取峰值最强的水平面 →
峰值只在该面内取 → 从**光轴 θ=0 起**往上找第一个使 `I(θ) < Ipk/2` 的采样，线性插值得半峰角
`θc` → `光束角 = 2·θc`（C 平面内 ±θc 对称）。**不是**「峰值角到半峰角的距离×2」：
本库多款面板/线槽灯的峰值在 θ=11~26°（略呈蝶形），按峰值角量会把 78° 算成 35.7°。
旧版（2026-12-08 上午）就是这么错的，已被 verifier 的独立复算抓出来并修正。

即：**光通量没有一个是抄额定值抄来的**。选灯用的是 `flux_lm_photometric`（可复算），
候选行里 `flux_source="ies_integrated"` 明写这件事，报告层看到 `flux_lm=null`
就照口径标未取证。

**「可复算」到什么程度，两个数别混着引用**：

- **独立实现差 ≤ 5.63%** —— 有人照 LM-63 自己写了一份解析器（`∫∫ I·sinθ dθ dφ`，δφ 加权）
  复算 26 份，与本索引比 worst 5.63%，20/26 在 1% 内。这个差是**积分方法差**
  （θ 向梯形、方位处理、端点约定），与文件是哪一份无关。
- **同一实现 0.000%** —— 用本仓的 `parse_ies` 重算，26/26 与索引逐位一致。这证明的是
  **「发给用户的文件没被改过」**（数据一致性），**不是**「配光被验证到小数点后六位」。

前者是物理可信度，后者是数据完整性，两件事。

## 取件与许可

- **OPPLE**：经 `ieslibrary.com` 的 OPPLE 厂商库下载
  （`https://ieslibrary.com/browse/download/ies/<hash>`，2026-12-08 取件）。
- **NVC**：取自本地归档（原始下载 2026-09-07，来源 `nvc-lighting.com.sg` 下载中心）。
  2026-12-08 复核时厂商站返回 **403**，未重新取件；索引里逐条 `source_note` 注明。
- 许可：IES/LDT 是厂商为照明设计用途免费发布的实测配光文件（IES-Library 声明：
  photometric files 可从厂商网站免费下载，不构成受版权保护的艺术作品）。
  本目录保留每份文件的取件 URL 以便复核。

## 复核方式

```bash
PYTHONPATH=src python -c "from optiflow.lamp_library import load_lamp_library, library_stats; lib, why = load_lamp_library(); print(len(lib or []), why, library_stats(lib))"
```

`photometry_ready` 少于 `total` 时，`problems` 会逐条点名哪个 sku、什么原因。

## 两条会绊人的事实（先看这个）

1. **本目录不在 `pyproject.toml` 的 `package-data` 里**。现在的白名单只有
   `web/*.html`、`spec/*.json`、`assets/*.docx`（都在 `src/optiflow/` 包内），
   而 `assets/ies/` 在仓库根、包外，所以 **`pip install` 装出来的 wheel 不会带这份灯库**，
   装完一跑就是「未接入（内置灯库缺失：…/assets/ies/lamp_library.json）」。这是按
   pyproject 的打包口径判定的，不是实测 wheel。**绿色版/便携版（整仓目录）才带得动它。**
   要修得改 `package-data` 并把 26 份 IES 挪进包内——那归打包那一轮（phase 2），
   数据的所有权在本目录，所以这条警告也写在这里。

2. **跑测试要用系统 `python`，不要用 `.venv/Scripts/python.exe`**。
   MCP 换成官方 SDK 后 `mcp.py` 依赖 `anyio`，本机 venv 里没装：
   `.venv/Scripts/python.exe -m pytest tests` 会直接
   `ModuleNotFoundError: No module named 'anyio'` 挂在 collection 阶段，一条测试都跑不了。
   正确姿势：
   ```bash
   PYTHONPATH=src python -m pytest tests -q
   ```
