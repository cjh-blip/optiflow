"""算法层引擎：TaskSpec → 布灯方案 + 预测指标 + 合规判定 + 诚实性说明。

流程（全部毫秒级，不需要任何软件在场）：

    TaskSpec
      → 每个房间算房间指数 K
      → 查利用系数 UF（或调用方自带厂商表）
      → 光通量法定灯具数 N
      → 居中网格排布（带距高比硬约束）
      → 逐点法算真实网格照度 → 均匀度 U0/U1
      → 合规判定：平均照度达标了吗？均匀度达标了吗？
      → 均匀度不达标时自动加密重排，并如实报出代价（平均照度会超标）

产出的是【预测方案】，不是仿真结论。要结论就得把方案提交给 DIALux 校核——
这正是算法层与软件层的分工（计划文档 Q7）。

一个容易被忽略的事实：**平均照度达标 ≠ 方案合格**。真实项目里 U0 先崩的情况很常见
（灯距太大，两灯之间出暗带）。所以这里把 U0 当一等公民，不达标就明说、并给出加密方案。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..ir import Fixture, Metric, Point, TaskSpec
from ..geometry import point_in_polygon
from ..u0_calibration import calibration_assumption, calibration_metric_status
from ..unified_illuminance import UnifiedIlluminance, unify_illuminance
from ..illuminance_calibration import (
    calibration_assumption as illuminance_calibration_assumption,
    calibration_metric_status as illuminance_calibration_metric_status,
    k_scaling_assumption,
)
from .layout import (
    DEFAULT_EDGE_FACTOR,
    DEFAULT_SHR_LIMIT,
    GridLayout,
    plan_grid,
    spacing_violation,
)
from . import standards
from .lumen import (
    DEFAULT_MAINTENANCE_FACTOR,
    DEFAULT_WORK_PLANE,
    average_illuminance,
    fixture_count,
    room_index,
    uf_lookup,
)
from .uniformity import Lambertian, PhotoFixture, UniformityReport, evaluate

#: EN 12464-1 对办公场所的均匀度下限（U0 = E_min / E_avg）
DEFAULT_U0_REQUIRED = 0.60

#: 均匀度不达标时，最多把灯数加到基准的几倍再放弃
MAX_FIXTURE_MULTIPLIER = 2.5

#: 自动搜索的最大评估次数（每次评估都要重算整个采样网格，不设上限会卡）

#: 边缘间距的候选值（从常规的 0.5 逐级推向墙）。
#: 这是改善 U0 最有效的旋钮——实测 31 盏灯：0.5→U0 0.52，0.25→U0 0.69，
#: 而把灯数从 31 加到 100 只挪到 0.52。房间角落暗是「边缘灯离墙太远」，不是「灯不够多」。
EDGE_FACTOR_CANDIDATES = (0.5, 0.4, 0.3, 0.25)

#: 轮廓把灯筛掉后最多再试几档（补 2 档 + 回退 1 档）。
#: 网格行列会跳变（名义 22 可能只排下 18 盏），所以逐档下探找最小可行档。
#: 上限不敢再大：每次重排都要重算整个采样网格，房间多时就是用户等在那儿的时间——
#: 实测有的轮廓连降 3 档都排不出中间值，再试也是空转。
MAX_SUPPLEMENT_ROUNDS = 3

#: 被剔比例不超过这个数就不补。规整房间本来就一盏不剔，
#: 稍微剔几盏就补会让网格行列跳变、超调反而更大（也白花评估时间）。
SUPPLEMENT_DROP_THRESHOLD = 0.10

#: 补完实布超过名义的这个倍数就是超调（多配的灯在报告里就是 LPD 变差），
#: 回退一档再判，回退后仍达标就用回退的那一档。
SUPPLEMENT_OVERSHOOT = 1.10

#: 直射占比低于这个值时提醒方案过度依赖墙面反射
MIN_DIRECT_FRACTION = 0.5

#: LPD 限值分两层，不能合成一条线判死：
#:  · 现行值（强制性规范）——**合规判定看这条**
#:    GB 55015-2021《建筑节能与可再生能源利用通用规范》表 3.3.7-3（办公）：
#:    普通办公室/会议室 300 lx ≤ 8.0 W/m²。出处核对：
#:    02_礼堂推广/_工作文件/礼堂方案修正记录_20260811.md（原表 3.3.7 系列 OCR 复核记录）。
#:  · 目标值（推荐性标准）——达标优化看这条
#:    GB/T 50034-2024《建筑照明设计标准》表 6.3.5：普通办公室、会议室 ≤ 6.5 W/m²。
#: 两者性质不同，一个判合规、一个判好不好，界面上分开显示。
LPD_CURRENT_LIMIT_W_PER_M2 = 8.0
LPD_TARGET_LIMIT_W_PER_M2 = 6.5
LPD_STANDARD_CURRENT = "GB 55015-2021 表 3.3.7-3（普通办公室/会议室 300 lx，现行值）"
LPD_STANDARD_TARGET = "GB/T 50034-2024 表 6.3.5（普通办公室、会议室，目标值）"

#: 会议室的标准照度档（GB/T 50034-2024 表 5.3.2：会议室 300 lx）。
#: 目标照度高于它属于超标准设计，套 300 lx 那行限值本身就是一个口径选择，
#: 必须写出来——不能默认套。
DEFAULT_STANDARD_LUX = 300.0

#: 灯具光效默认值（lm/W）。IR 里没功率时用它从光通量反推功率，
#: 并且**必须把「按光效 X lm/W 假定」写进产出**，不许默默拿一个 30 W 顶上。
DEFAULT_LUMINOUS_EFFICACY = 100.0

#: 能力声明里要写的限制——算法层最容易被误当成仿真结果，所以写得直白些。
ALGO_LIMITS = [
    "结果是【预测方案】不是仿真结论：用利用系数法 + 朗伯配光近似算出来的，未做光线追踪",
    "利用系数默认表是工程经验值不是厂商数据；真实项目必须用厂商 UF/IES 覆盖，或用 DIALux 校核",
    "均匀度与直射照度按点光源近似 + 朗伯配光算；真实 LED 面板配光有差异，精确值以实测配光为准",
    "不处理家具遮挡与二次反射的逐点分布：有家具的房间 DIALux 结果会低于本预测",
]


@dataclass
class RoomPlan:
    """单个房间的布灯方案。"""

    space_id: str
    area: float
    room_index: float
    utilization_factor: float
    maintenance_factor: float
    target_lux: float
    u0_required: float
    lumen_method_count: int
    layout: GridLayout
    edge_factor: float
    uniformity: UniformityReport
    full_report: UniformityReport
    predicted_avg_lumen: float
    predicted_avg_initial: float
    flux_per_fixture: float
    fixtures: List[Fixture]
    warnings: List[str] = field(default_factory=list)
    relayout: Optional[Dict[str, Any]] = None
    #: 轮廓筛掉灯后的补灯记录（None ＝ 不需要补）。
    #: 字段：nominal_count / actual_before / dropped_ratio / rounds / actual_after / nominal_after
    supplement: Optional[Dict[str, Any]] = None
    #: 不达标项的结构化输出。每项：metric / label / actual / target / unit /
    #: gap / gap_pct / cause / action——界面拿去直接显示，不用再解析 warning 文本。
    shortfalls: List[Dict[str, Any]] = field(default_factory=list)
    #: 照明功率密度（W/m²）与两层限值。
    #: lpd_compliant 只保留算法口径比较（现行值 8.0），不作合规结论；
    #: lpd_meets_target 只保留目标值比较（推荐 6.5）。照度链路校准前，
    #: 报告与界面把 LPD 标为算法口径，不能拿这两个布尔下结论。
    #: 为 None 表示没算出功率，既不是合规也不是不合规。
    power_total_w: Optional[float] = None
    power_density: Optional[float] = None
    lpd_current_limit: Optional[float] = None
    lpd_target_limit: Optional[float] = None
    lpd_compliant: Optional[bool] = None
    lpd_meets_target: Optional[bool] = None
    #: 计算时使用的净高（米）。来源由调用方说明；IR 里的值可能是 ParseConfig 默认，
    #: 不一定是从图纸实测出来的。
    ceiling_height: Optional[float] = None
    #: 房间类型与对标依据。room_type 为空就是未指定，不出标准对标结论。
    room_type: str = ""
    standard_key: Optional[str] = None
    standard_basis: str = ""
    #: 档位口径：标准照度档多少、本次目标多少、限值是怎么套的。
    lpd_basis: str = ""
    #: 功率是怎么来的：IR 里的 properties["power"] / 调用方给的 / 按光效假定。
    power_source: str = ""
    #: 目标照度与 U0 目标是从哪来的（空间自带 / 任务显式 / 判据表 / 默认）。
    #: 不写清的话「0.6」到底是谁定的没人知道。
    target_basis: str = ""
    u0_basis: str = ""
    #: 每个指标的状态：computed / not_computed / not_specified / not_in_standard。
    #: **没算不等于算了且合格**，报告里必须长得不一样。
    metric_status: Dict[str, str] = field(default_factory=dict)
    #: 口径统一后的 E_avg/E_min/E_max/U0；旧的 uniformity 仍保留作直射审计。
    unified_illuminance: Optional[UnifiedIlluminance] = None

    @property
    def e_avg(self) -> float:
        if self.unified_illuminance is not None:
            return self.unified_illuminance.e_avg
        return self.predicted_avg_lumen

    @property
    def e_min(self) -> float:
        if self.unified_illuminance is not None:
            return self.unified_illuminance.e_min
        return self.uniformity.e_min

    @property
    def e_max(self) -> float:
        if self.unified_illuminance is not None:
            return self.unified_illuminance.e_max
        return self.uniformity.e_max

    @property
    def u0(self) -> float:
        if self.unified_illuminance is not None:
            return self.unified_illuminance.u0
        return self.uniformity.u0

    @property
    def uniformity_ok(self) -> bool:
        return self.u0 >= self.u0_required - 1e-9

    @property
    def direct_fraction(self) -> float:
        if self.predicted_avg_initial <= 0:
            return 0.0
        return self.full_report.e_avg / self.predicted_avg_initial


@dataclass
class LayoutPlan:
    """整份方案（可能含多个房间）。"""

    rooms: List[RoomPlan]
    metrics: List[Metric]
    assumptions: List[str]
    warnings: List[str]

    @property
    def fixtures(self) -> List[Fixture]:
        out: List[Fixture] = []
        for room in self.rooms:
            out.extend(room.fixtures)
        return out

    @property
    def meets_illuminance(self) -> bool:
        return all(r.e_avg >= r.target_lux - 1e-6 for r in self.rooms)

    @property
    def meets_uniformity(self) -> bool:
        return all(r.uniformity_ok for r in self.rooms)

    @property
    def compliant(self) -> bool:
        return self.meets_illuminance and self.meets_uniformity

    def metric(self, name: str) -> Optional[float]:
        for m in self.metrics:
            if m.name == name:
                return m.value
        return None


def _polygon_area(polygon: Sequence[Tuple[float, float]]) -> float:
    """鞋带公式（与 IR 的 Space.area 同口径）。"""
    if len(polygon) < 3:
        return 0.0
    total = 0.0
    ring = list(polygon)
    if ring[0] != ring[-1]:
        ring = ring + [ring[0]]
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _evaluate_count(count: int, polygon, flux: float, spacing: float, margin: float,
                    shr_limit: float, height_above_plane: float,
                    edge_factor: float = DEFAULT_EDGE_FACTOR,
                    ) -> Tuple[GridLayout, UniformityReport, UniformityReport]:
    """给定灯数算一遍：布局 + 均匀度口径采样 + 全房间口径采样。"""
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    length, width = max(xs) - min(xs), max(ys) - min(ys)
    layout = plan_grid(count, length, width, origin=(min(xs), min(ys)),
                       height=height_above_plane, shr_limit=shr_limit,
                       edge_factor=edge_factor)
    # 非矩形房间：外接网格里会有点落在房间轮廓外（凹角/缺口），这里先剔掉，
    # 让 layout.count / 均匀度评估 / 灯具导出三处用同一组位置。
    # （2026-10-08 被跨步骤护栏抓现行：plan.fixture_count==export.fixtures 不一致。）
    inside = [(x, y) for x, y in layout.positions if point_in_polygon(x, y, polygon)]
    if len(inside) != len(layout.positions):
        layout = replace(layout, positions=inside)
    distribution = Lambertian(flux=flux)
    photo = [PhotoFixture(x=x, y=y, height=height_above_plane, distribution=distribution)
             for x, y in layout.positions]
    report = evaluate(polygon, photo, spacing=spacing, margin=margin)
    # 交叉校验要用「整个房间」的口径：均匀度那套采样扣掉了贴墙暗带，
    # 拿它跟光通量法的全房间平均值比是无意义的（苹果比橘子）。
    full = evaluate(polygon, photo, spacing=spacing, margin=0.0)
    return layout, report, full


def plan_layout(task: TaskSpec, *,
                flux_per_fixture: Optional[float] = None,
                shr_limit: float = DEFAULT_SHR_LIMIT,
                margin: float = 0.5,
                spacing: float = 0.25,
                u0_required: Optional[float] = None,
                solve_uniformity: bool = True,
                uf_table: Optional[Dict[Tuple[float, float], Dict[float, float]]] = None) -> LayoutPlan:
    """算出整份布灯方案。纯计算，不接触任何外部软件。

    flux_per_fixture 缺省时按：task.extra["flux"] → 第一个 fixture 的 properties["flux"] → 报错。
    光通量是硬信息，猜一个数会让整份方案变成编造，所以宁可报错。

    solve_uniformity=True 时，若 U0 不达标会自动加密重排；加密的代价（平均照度超标）
    会写进 warning，不会假装没发生。
    """
    if not task.spaces:
        raise ValueError("TaskSpec 里没有空间，无法布灯")

    if flux_per_fixture is None:
        flux_per_fixture = task.extra.get("flux")
    if flux_per_fixture is None:
        for f in task.fixtures:
            if "flux" in f.properties:
                flux_per_fixture = f.properties["flux"]
                break
    if flux_per_fixture is None:
        raise ValueError(
            "缺少单灯光通量：请在 task.extra['flux'] 或 fixtures[].properties['flux'] 里给出。"
            "光通量是硬信息，猜一个会让整份方案变成编造。"
        )
    flux_per_fixture = float(flux_per_fixture)

    _task_target_explicit = (task.target_of("illuminance_avg") is not None
                             or "target_lux" in task.extra)
    target_lux = task.target_of("illuminance_avg")
    if target_lux is None:
        target_lux = float(task.extra.get("target_lux", 500.0))

    _task_u0_explicit = (u0_required is not None  # 函数参数显式传入
                         or task.target_of("uniformity_u0") is not None
                         or "uniformity_u0" in task.extra)
    if u0_required is None:
        u0_required = task.target_of("uniformity_u0")
    if u0_required is None:
        u0_required = float(task.extra.get("uniformity_u0", DEFAULT_U0_REQUIRED))

    maintenance = float(task.extra.get("maintenance_factor", DEFAULT_MAINTENANCE_FACTOR))

    assumptions: List[str] = []
    all_warnings: List[str] = []
    rooms: List[RoomPlan] = []

    # 照度档位先行提示：400 lx 不在标准分级里（GB/T 50034-2024 第 4.1.1 条），
    # 用户得知道自己在做非标设定——这比折算口径重要。
    if not standards.is_standard_lux(target_lux):
        lo, hi = standards.nearest_levels(target_lux)
        near = "与".join(f"{v:.0f} lx" for v in (lo, hi) if v is not None) or "（超出表范围）"
        all_warnings.append(
            f"目标照度 {target_lux:.0f} lx 不是标准照度档（{standards.ILLUMINANCE_LEVELS_REF}"
            f"规定的分级）；最近的标准档是 {near}，本次属于非标设定")

    for space in task.spaces:
        if space.geometry.kind != "room":
            all_warnings.append(f"跳过非房间空间 {space.id}（kind={space.geometry.kind}）")
            continue
        polygon = [(p.x, p.y) for p in space.geometry.outline]
        area = _polygon_area(polygon)
        if area <= 0:
            all_warnings.append(f"跳过零面积空间 {space.id}")
            continue

        # ---- 本房间的判据与目标（都必须能说出依据）------------------------
        std = standards.lookup(space.room_type)

        # 照度目标优先级：空间自带 > 任务显式 > 判据表标准值 > 内置默认。
        # 多房间图纸上同一张图可以一间会议室 300 lx、一条走廊 50 lx。
        if space.target_lux is not None:
            room_target = float(space.target_lux)
            target_basis = "空间自带目标值"
        elif _task_target_explicit:
            room_target = target_lux
            target_basis = "任务显式指定"
        elif std is not None and std.illuminance_lux is not None:
            room_target = float(std.illuminance_lux)
            target_basis = f"判据表【{std.label}】标准值（{std.sources['illuminance']}）"
        else:
            room_target = target_lux
            target_basis = "内置默认（房间类型未指定，无标准可依）"

        # U0 目标：判据表优先（走廊 0.40 / 办公 0.60 不同），没类型才回落默认。
        # U0 目标优先级：任务显式 > 判据表 > 默认。
        # 判据表是**默认建议**，constraints 里写死的目标是显式要求，不该被压掉——
        # 压掉它的后果是「我要 U0≥0.7」静默变成 0.6，跟「静默传 4.0 层高」是同一类错。
        # 覆盖关系写进 u0_basis，不留在代码里。
        if _task_u0_explicit:
            room_u0 = u0_required
            u0_basis = "任务显式指定"
            if std is not None and std.u0_limit is not None:
                u0_basis += (f"，覆盖判据表【{std.label}】的 {std.u0_limit:.2f}"
                             f"（{std.sources['u0']}）")
        elif std is not None and std.u0_limit is not None:
            room_u0 = float(std.u0_limit)
            u0_basis = f"判据表【{std.label}】（{std.sources['u0']}）"
        else:
            room_u0 = DEFAULT_U0_REQUIRED
            u0_basis = f"默认 {DEFAULT_U0_REQUIRED:.2f}，非按类型（房间类型未指定）"

        mount_height = space.geometry.height
        if mount_height is None:
            raise ValueError(f"空间 {space.id} 缺 geometry.height，算不出房间指数")
        work_plane = space.work_plane if space.work_plane is not None else DEFAULT_WORK_PLANE
        ceiling_r = float(space.reflectance.get("ceiling", 0.70))
        wall_r = float(space.reflectance.get("wall", 0.50))

        xs = [p[0] for p in polygon]
        ys = [p[1] for p in polygon]
        length, width = max(xs) - min(xs), max(ys) - min(ys)
        height_above_plane = mount_height - work_plane

        k = room_index(length, width, mount_height, work_plane)
        uf = uf_lookup(k, ceiling_r, wall_r, table=uf_table)
        count = fixture_count(room_target, area, flux_per_fixture, uf, maintenance)

        # solve_uniformity=False 时必须退回【常规排布】而不是仍然偷偷挑最优——
        # 否则「关掉求解器」和「打开求解器」给出同一个方案，这个开关就是假的。
        edge_candidates = EDGE_FACTOR_CANDIDATES if solve_uniformity else (DEFAULT_EDGE_FACTOR,)

        def best_at(n: int) -> Tuple[GridLayout, UniformityReport, UniformityReport, float]:
            """给定灯数，在允许的边缘间距候选里挑 U0 最好的那个排布。"""
            best = None
            for ef in edge_candidates:
                lay, rep, fl = _evaluate_count(
                    n, polygon, flux_per_fixture, spacing, margin, shr_limit,
                    height_above_plane, ef)
                # 同分时偏好更大的 edge_factor（更接近常规排布，边缘灯不至于贴墙）
                key = (rep.u0, ef)
                if best is None or key > best[0]:
                    best = (key, lay, rep, fl, ef)
            assert best is not None
            _k, lay, rep, fl, ef = best
            return lay, rep, fl, ef

        layout, report, full, edge_factor = best_at(count)

        # 外接矩形上排出的格子会被房间轮廓筛掉一部分（凹角/缺口），而照度是按
        # **筛完的实布盏数**算的——不补回来，实际照度永远低于目标。
        # 实测（97.66 m²、UF 0.6365、MF 0.80、Φ3000）：名义 20/26/32 盏，
        # 实布只有 16/22/26 盏，照度 250.3/344.1/406.7，恒为目标值的 0.81~0.83。
        # 上述 406.7 是补灯前的历史值（旧测法：层高 4.0、目标 500、名义 32/实布 26）。
        # 2026-11-24 用 208 真图（17 点轮廓、层高 2.8、目标 500、MF 0.80）复测：
        # 补灯后 524.8 lx，但 U0 0.501 / LPD 8.91 仍不达标；406.7 不再代表当前默认结果。
        nominal_count = count
        # 局部补一格：nx×ny 只差一盏时，补满短排的 U0 常常跳变（实测 23→24：
        # 0.4597→0.5551）。这不是「补灯」，是排布层把网格补满；名义盏数不变。
        local_bump: Optional[Dict[str, Any]] = None
        if layout.count == count and layout.nx * layout.ny == count + 1:
            plus_layout, plus_report, plus_full, plus_edge = best_at(count + 1)
            if plus_layout.count == count + 1 and plus_report.u0 > report.u0 + 1e-9:
                local_bump = {
                    "from": count, "to": count + 1,
                    "base_u0": report.u0, "u0": plus_report.u0,
                    "edge_factor": plus_edge,
                }
                layout, report, full, edge_factor = (
                    plus_layout, plus_report, plus_full, plus_edge)
                count += 1
        supplement: Optional[Dict[str, Any]] = None
        dropped_ratio = 1.0 - (layout.count / nominal_count if nominal_count else 1.0)
        if layout.count < nominal_count and dropped_ratio > SUPPLEMENT_DROP_THRESHOLD:
            actual_before = layout.count
            rounds = 0
            # 按「名义/实布」等比补。一次到位估不准：网格行列会跳变，
            # 名义 26 补到 31 反而只排下 25 盏，所以允许再来一轮，最多 2 轮。
            while rounds < 2 and layout.count < nominal_count:
                rounds += 1
                grow = nominal_count / max(layout.count, 1)
                candidate = max(count + 1, int(count * grow + 0.999))
                layout, report, full, edge_factor = best_at(candidate)
                count = candidate
            # 超调：补过头就是多配灯，报告里会变成 LPD 变差。这里按**照度**判，
            # 不按盏数——名义本身是向上取整的，用盏数卡边界会一直误判。
            guard = 0
            while (layout.count > nominal_count and guard < MAX_SUPPLEMENT_ROUNDS
                   and average_illuminance(layout.count, flux_per_fixture, uf, area,
                                           maintenance) > room_target * SUPPLEMENT_OVERSHOOT):
                guard += 1
                rounds += 1
                back = count - 1                 # 逐档下探，不二分（二分容易一下跳过可行档）
                if back < nominal_count:
                    break
                lay2, rep2, full2, ef2 = best_at(back)
                if lay2.count < nominal_count:
                    break                     # 降档后不达标了，保留上一档
                layout, report, full, edge_factor = lay2, rep2, full2, ef2
                count = back
            supplement = {
                "nominal_count": nominal_count,
                "actual_before": actual_before,
                "dropped_ratio": round(dropped_ratio, 4),
                "rounds": rounds,
                "actual_after": layout.count,
                "nominal_after": count,
            }

        room_warnings: List[str] = []
        violation = spacing_violation(layout)
        if violation:
            room_warnings.append(violation)

        relayout: Optional[Dict[str, Any]] = None
        if solve_uniformity and report.u0 < room_u0 - 1e-9:
            base_count, base_u0 = count, report.u0
            ceil_count = int(count * MAX_FIXTURE_MULTIPLIER)
            # 只做 ±1 局部搜索：23→24 的 U0 跳变（0.4597→0.5551）不能再被
            # count//8=2 跳过；但把 4 m 房间整段 1..2.5 倍逐盏算，会把一次规划
            # 拖到几分钟。邻盏是必须看的，远处不再用粗步长扫。
            candidates = [count + 1, count - 1]
            seen: set[int] = set()
            for candidate in candidates:
                if candidate in seen or candidate <= 0 or candidate > ceil_count:
                    continue
                seen.add(candidate)
                c_layout, c_report, c_full, c_ef = best_at(candidate)
                if c_report.u0 >= room_u0 - 1e-9:
                    relayout = {
                        "base_count": base_count,
                        "base_u0": base_u0,
                        "count": candidate,
                        "u0": c_report.u0,
                        "edge_factor": c_ef,
                        "illuminance_avg": average_illuminance(
                            candidate, flux_per_fixture, uf, area, maintenance),
                    }
                    layout, report, full, edge_factor = c_layout, c_report, c_full, c_ef
                    count = candidate
                    break

        # _evaluate_count 已把房间轮廓外的位置剔掉（凹角/缺口），这里只用它算出的位置。
        inside_positions = list(layout.positions)
        if supplement is not None:
            if layout.count >= supplement["nominal_count"]:
                room_warnings.append(
                    f"房间轮廓筛掉了 {supplement['nominal_count'] - supplement['actual_before']} 盏，"
                    f"已按比例加灯补回（名义 {supplement['nominal_count']}→"
                    f"{supplement['nominal_after']} 盏，{supplement['rounds']} 轮，"
                    f"实布 {supplement['actual_before']}→{layout.count} 盏）"
                )
            else:
                room_warnings.append(
                    f"该轮廓下补不足：名义要 {supplement['nominal_count']} 盏，补 "
                    f"{supplement['rounds']} 轮后实布最多 {layout.count} 盏"
                    f"（轮廓把 {supplement['nominal_count'] - supplement['actual_before']} 盏"
                    f"筛在外面，加灯也补不回来）；照度仍低于目标，需要更窄配光的灯具"
                    f"或改布灯方式"
                )
        actual_count = len(inside_positions)

        predicted_initial = average_illuminance(actual_count, flux_per_fixture, uf, area, 1.0)
        predicted_lumen = average_illuminance(actual_count, flux_per_fixture, uf, area, maintenance)
        unified = unify_illuminance(report, predicted_lumen, maintenance)
        if unified.u0 < room_u0 - 1e-9:
            bump_note = ""
            if local_bump:
                bump_note = (
                    f"；另把 {local_bump['from']} 盏补到 {local_bump['to']} 盏补满网格，"
                    f"U0 {local_bump['base_u0']:.2f}→{local_bump['u0']:.2f}")
            room_warnings.append(
                f"算法口径下均匀度 U0={unified.u0:.2f} 低于要求 {room_u0:.2f}；已把灯数试到 {count} 盏、"
                f"边缘间距推到 {edge_factor:.2f} 仍不达标{bump_note}。先查布点：当前 "
                f"{layout.nx}×{layout.ny} 网格实际 {layout.count} 盏，盏数落在网格缺口上会显著"
                f"拉低 U0；不能据此判定设计不达标；配光是否有责，要等实测 IES"
            )
        elif relayout is not None:
            over = relayout["illuminance_avg"] / room_target - 1.0
            note = "" if relayout["count"] == relayout["base_count"] else (
                f"、灯数从 {relayout['base_count']} 加到 {relayout['count']}"
            )
            room_warnings.append(
                f"为满足 U0>={room_u0:.2f}，把边缘间距收到 {relayout['edge_factor']:.2f} 个格距"
                f"{note}（U0 {relayout['base_u0']:.2f}→{relayout['u0']:.2f}）；"
                f"代价是平均照度升到 {relayout['illuminance_avg']:.0f} lx（超目标 {over:.0%}）"
            )
        elif solve_uniformity and edge_factor < DEFAULT_EDGE_FACTOR - 1e-9:
            # 只靠收紧边缘间距就达标了（灯数没动）——这件事同样必须说出来：
            # 用户以为自己拿到的是常规排布，实际上边缘灯已经贴到墙边了。
            conventional_u0 = _evaluate_count(
                count, polygon, flux_per_fixture, spacing, margin, shr_limit,
                height_above_plane, DEFAULT_EDGE_FACTOR)[1].u0
            room_warnings.append(
                f"为满足 U0>={room_u0:.2f}，边缘间距从 {DEFAULT_EDGE_FACTOR:.2f} 收到 "
                f"{edge_factor:.2f} 个格距（U0 {conventional_u0:.2f}→{report.u0:.2f}，灯数不变）；"
                f"边缘灯更贴墙，注意与窗帘盒/墙面的安装冲突"
            )

        if predicted_initial > 0:
            direct_fraction = full.e_avg / predicted_initial
            if direct_fraction > 1.0 + 1e-3:
                room_warnings.append(
                    f"仅直射照度 {full.e_avg:.1f} lx 已超过含反射的初始总量 "
                    f"{predicted_initial:.1f} lx（直射占比 {direct_fraction:.0%}）："
                    f"内置利用系数表对这个房间偏低，灯具数会偏保守；"
                    f"建议用厂商 UF/IES 或直接交 DIALux 校核"
                )
            elif direct_fraction < MIN_DIRECT_FRACTION:
                room_warnings.append(
                    f"直射占比仅 {direct_fraction:.0%}（直射 {full.e_avg:.1f} lx / 初始总量 "
                    f"{predicted_initial:.1f} lx），方案高度依赖墙面反射；"
                    f"墙面吸光或家具遮挡时实际会更暗，务必用 DIALux 校核"
                )

        # 照明功率密度（LPD）。功率从哪来必须说清楚：不能默默拿一个 30 W 顶上。
        power_per_fixture: Optional[float] = None
        power_source = ""
        if task.fixtures:
            given = [f.properties.get("power") for f in task.fixtures
                     if f.properties.get("power")]
            if given:
                power_per_fixture = float(given[0])
                power_source = "灯具条目 properties[\"power\"]"
        if power_per_fixture is None and task.extra.get("fixture_power_w"):
            power_per_fixture = float(task.extra["fixture_power_w"])
            power_source = "调用方指定 fixture_power_w"
        if power_per_fixture is None:
            efficacy = float(task.extra.get("luminous_efficacy", DEFAULT_LUMINOUS_EFFICACY))
            power_per_fixture = flux_per_fixture / efficacy
            power_source = (
                f"按光效 {efficacy:.0f} lm/W 从 {flux_per_fixture:.0f} lm 反推"
                f"（IR 里没有功率字段）")
        power_total = power_per_fixture * actual_count
        power_density = power_total / area

        # 判据从房间类型查表。空就是不查——**不默认套会议室**，也不拿最像的顶替。
        std = standards.lookup(space.room_type)
        if std is None:
            where = ("未指定房间类型" if not space.room_type
                     else f"房间类型 {space.room_type!r} 本工作区未收录判据")
            standard_basis = f"{where}，未做标准对标；下面只给实测值"
            current_limit: Optional[float] = None
            target_limit: Optional[float] = None
        else:
            standard_basis = (
                f"按【{std.label}】：照度标准值 {std.illuminance_lux:.0f} lx、"
                f"UGR≤{std.ugr_limit:.0f}、U0≥{std.u0_limit:.2f}、Ra≥{std.ra_limit:.0f}"
                f"（{std.sources['illuminance']}）；LPD 现行值 ≤{std.lpd_current:g}"
                f"（{std.sources['lpd_current']}）、目标值 ≤{std.lpd_target:g}"
                f"（{std.sources['lpd_target']}）")
            current_limit = std.lpd_current
            target_limit = std.lpd_target
        lpd_compliant = (None if current_limit is None
                         else power_density <= current_limit + 1e-9)
        lpd_meets_target = (None if target_limit is None
                            else power_density <= target_limit + 1e-9)

        # 照度档位：400 lx 不是标准分级里的一档（GB/T 50034-2024 第 4.1.1 条）。
        # 这件事比折算口径重要——用户得知道自己在做一个非标设定。
        lpd_basis = "算法口径估算（暂不作结论）：" + standard_basis
        if std is not None and room_target > (std.illuminance_lux or 0) + 1e-6:
            scaled = (std.lpd_current * room_target / std.illuminance_lux
                      if std.lpd_current and std.illuminance_lux else None)
            lpd_basis += (
                f"；本房目标 {room_target:.0f} lx 高于该类型标准值 "
                f"{std.illuminance_lux:.0f} lx，属于超标准设计")
            if scaled is not None:
                lpd_basis += (f"；若按线性折算，现行值上限约 {scaled:.2f} W/m²"
                              f"（类比折算，非标准原文），本结果不折算")

        # 不达标要给人话，不只给一句 warning：界面要能直接摆出
        # 「哪项、实测多少、目标多少、差多少、为什么、怎么办」。
        shortfalls: List[Dict[str, Any]] = []
        if predicted_lumen < room_target - 1e-6:
            short_pct = (room_target - predicted_lumen) / room_target * 100.0
            if supplement is not None and layout.count < supplement["nominal_count"]:
                cause = (
                    f"房间轮廓是凹形/带缺口，外接网格上有 "
                    f"{supplement['nominal_count'] - supplement['actual_before']} 盏落在轮廓外；"
                    f"按比例补灯 {supplement['rounds']} 轮后实布最多 {layout.count} 盏，"
                    f"补不上去了")
                action = "换光通量更大的灯具，或改布灯方式（沿轮廓带状布置）"
            else:
                cause = (
                    "按当前单灯光通量与利用系数，这个面积的房间里排不下足够多的灯"
                    f"（已布 {actual_count} 盏，仍需更多）")
                action = "换光通量更大的灯具，或增加安装点位"
            shortfalls.append({
                "metric": "illuminance_avg", "label": "平均照度",
                "actual": round(predicted_lumen, 1), "target": round(room_target, 1),
                "unit": "lx", "gap": round(predicted_lumen - room_target, 1),
                "gap_pct": round(short_pct, 1),
                "cause": cause, "action": action,
            })
        if unified.u0 < room_u0 - 1e-9:
            shortfalls.append({
                "metric": "uniformity_u0", "label": "均匀度 U0",
                "actual": round(unified.u0, 3), "target": round(room_u0, 2),
                "unit": "", "direction": "under", "severity": "below_target",
                "gap": round(unified.u0 - room_u0, 3),
                "gap_pct": round((room_u0 - unified.u0) / room_u0 * 100.0, 1),
                "cause": (
                    f"算法口径下不达标：当前 {layout.nx}×{layout.ny} 网格实际布 {layout.count} 盏"
                    f"（名义 {nominal_count} 盏），边缘间距 {edge_factor:.2f} 个格距；"
                    "U0 对盏数与网格形状敏感，盏数落在网格缺口上会先拉低均匀度；"
                    "不能据此判定设计不达标，也不能据此判定配光不够宽"),
                "action": "先补轮廓筛掉的灯、试相邻盏数让网格落满；仍不达标再用厂商 IES 复核配光；不能把算法口径写成设计结论",
            })
        # LPD 分两层判：算法口径下高于现行值进 shortfalls；
        # 但照度链路还有 −15.4% 的未定偏差，LPD 不能写成合规/不合规结论。
        if not lpd_compliant and current_limit is not None:
            need_efficacy = actual_count * flux_per_fixture / (current_limit * area)
            shortfalls.append({
                "metric": "power_density", "label": "照明功率密度 LPD（算法口径）",
                "actual": round(power_density, 2), "target": current_limit,
                "unit": "W/m2", "direction": "over", "severity": "estimated_over",
                "gap": round(power_density - current_limit, 2),
                "gap_pct": round((power_density - current_limit)
                                 / current_limit * 100.0, 1),
                "cause": (
                    f"算法口径估算：{actual_count} 盏 × {power_per_fixture:.1f} W ÷ {area:.2f} m² "
                    f"= {power_density:.2f} W/m²，高于现行值 {current_limit:g} W/m²"
                    f"（{std.sources['lpd_current'] if std else LPD_STANDARD_CURRENT}）；"
                    f"功率来源：{power_source}。{lpd_basis}。补灯把照度补够了，"
                    "但灯越多功率越大，照度与 LPD 在这里互相打架；因照度链路校准 "
                    "−15.4%，不据此下结论"),
                "action": (
                    f"按算法口径估算，换光效更高的灯具（同光通量下功率更小；要在现行值下需光效 ≥ "
                    f"{need_efficacy:.0f} lm/W），或减少盏数改用更大功率的灯具；"
                    "LPD 结论等照度链路校准定下来再给"),
                "standard": (std.sources["lpd_current"] if std else LPD_STANDARD_CURRENT),
            })
            if predicted_lumen >= room_target - 1e-6:
                room_warnings.append(
                    f"算法口径估算：照度 {predicted_lumen:.1f} lx ≥ {room_target:.0f} lx，"
                    f"LPD {power_density:.2f} W/m² 高于现行值 {current_limit:g} W/m²；"
                    f"现有灯具下这两个指标无法同时满足，需要换更高光效的灯具"
                    f"（≥{need_efficacy:.0f} lm/W）；LPD 暂不作结论")
        elif lpd_compliant and not lpd_meets_target and target_limit is not None:
            room_warnings.append(
                f"算法口径估算：LPD {power_density:.2f} W/m² 低于现行值 {current_limit:g}，"
                f"但未达到目标值 {target_limit:g} W/m²；这是优化空间，"
                "LPD 暂不作结论")

        fixtures = [
            Fixture(
                id=f"{space.id}-L{i + 1}",
                name=str(task.extra.get("fixture_name", "灯具")),
                position=Point(x=round(x, 3), y=round(y, 3), z=round(mount_height, 3)),
                properties={"flux": flux_per_fixture},
            )
            for i, (x, y) in enumerate(inside_positions)
        ]

        # 每个指标的状态——**没算不等于算了且合格**，半年后靠这个分得清。
        #   computed        算了，且有类型时已按判据比对
        #   not_computed    算法层没实现（UGR/Ra）
        #   not_specified   房间类型未指定，无标准可依
        #   not_in_standard 该类型标准里这一格未收录
        #
        # UGR 与 Ra 为何是 not_computed（写给下一个人）：
        #   算 UGR 需要灯具配光曲线（IES/LDT 逐角度光强分布）+ 房间反射率 + 观察点；
        #   算 Ra 需要光源光谱功率分布（SPD）。当前 IR 只有光通量一个标量，两个都算不了。
        #   配光曲线解析在灯库那条线（另仓）。**不要拿余弦定律凑一个填进来**，那是造假数据。
        metric_status: Dict[str, str] = {}
        for _name, _limit_attr in (("illuminance_avg", "illuminance_lux"),
                                   ("uniformity_u0", "u0_limit"),
                                   ("power_density", "lpd_current"),
                                   ("ugr", "ugr_limit"),
                                   ("ra", "ra_limit")):
            if _name in ("ugr", "ra"):
                metric_status[_name] = "not_computed"
            elif std is None:
                metric_status[_name] = "not_specified"
            elif getattr(std, _limit_attr, None) is None:
                metric_status[_name] = "not_in_standard"
            else:
                metric_status[_name] = "computed"
        # U0 是算法口径，校准只覆盖一个 DIALux 同构样本；把这个状态显式带出去，
        # 避免报告把「算法口径下不达标」写成「设计不达标」。
        metric_status["uniformity_u0_calibration"] = calibration_metric_status()
        # 照度校准单独一格，不能和 U0 合成一个笼统的「校准」。
        metric_status["illuminance_avg_calibration"] = illuminance_calibration_metric_status()

        rooms.append(RoomPlan(
            space_id=space.id, area=area, room_index=k, utilization_factor=uf,
            maintenance_factor=maintenance, target_lux=room_target, u0_required=room_u0,
            # 这里报的是**流明法算出的原始名义值**，不是补灯后的名义值：
            # 补灯出来的那些盏是为了抵消轮廓筛选，不改变「这个房间按面积本该多少盏」。
            lumen_method_count=nominal_count, layout=layout, uniformity=report, full_report=full,
            unified_illuminance=unified,
            edge_factor=edge_factor,
            predicted_avg_lumen=predicted_lumen, predicted_avg_initial=predicted_initial,
            flux_per_fixture=flux_per_fixture, fixtures=fixtures,
            warnings=room_warnings, relayout=relayout, supplement=supplement,
            shortfalls=shortfalls,
            power_total_w=round(power_total, 1),
            power_density=round(power_density, 2),
            lpd_current_limit=current_limit,
            lpd_target_limit=target_limit,
            lpd_compliant=lpd_compliant, lpd_meets_target=lpd_meets_target,
            lpd_basis=lpd_basis,
            ceiling_height=float(space.geometry.height),
            room_type=str(space.room_type or ""),
            standard_key=(std.key if std else None),
            standard_basis=standard_basis,
            power_source=power_source,
            target_basis=target_basis,
            u0_basis=u0_basis,
            metric_status=metric_status,
        ))
        all_warnings.extend(f"{space.id}: {w}" for w in room_warnings)

    if not rooms:
        raise ValueError("没有任何可布灯的房间（全部被跳过）")

    assumptions.append(
        f"利用系数取【{'调用方提供的表' if uf_table else '内置工程默认表'}】，"
        f"维护系数取 {maintenance:.2f}"
    )
    for r in rooms:
        if r.ceiling_height is not None:
            assumptions.append(
                f"空间 {r.space_id} 层高按 {r.ceiling_height:.2f} m 计算；"
                "若该值来自 ParseConfig.default_ceil_h，它是假设，不是图纸实测")
        if r.power_source:
            if r.power_total_w and r.fixtures:
                per = r.power_total_w / len(r.fixtures)
                assumptions.append(
                    f"空间 {r.space_id} 功率按 {per:.1f} W/盏 计（来源：{r.power_source}）；"
                    "LPD 是估算值，换真实灯具功率后要重算")
            else:
                assumptions.append(f"空间 {r.space_id} 功率来源：{r.power_source}")
    assumptions.append("配光按半球朗伯近似（I(γ)=(Φ/π)cosγ）；真实面板需换实测 IES 配光")
    assumptions.append(
        "illuminance_avg 是含二次反射的设计值（乘了维护系数）；"
        "illuminance_direct_avg 是仅直射、初始光通量的值，两者口径不同，不可直接相减"
    )
    assumptions.append(
        "照度口径：E_avg/E_min/E_max/U0 已统一为逐点直射网格×MF，再加均匀反射近似；"
        "反射量用 UF 总平均锚定，不是物理辐射度解。direct_avg 仍保留作审计，不参与主口径。U0 严格等于 E_min/E_avg"
    )
    assumptions.append(f"均匀度按 {spacing} m 网格、距墙 {margin} m 边距采样")
    assumptions.append(calibration_assumption())
    assumptions.append(illuminance_calibration_assumption())
    if any((r.room_index or 0.0) >= 2.0 for r in rooms):
        assumptions.append(k_scaling_assumption())
    assumptions.append(
        "边缘间距因子：" + "、".join(
            f"{r.space_id}={r.edge_factor:.2f}" for r in rooms
        ) + "（0.5 = 常规贴墙半格距）"
    )
    # 调用方给的假设（比如「这间房没有层高信息，按 4.0 m 算」）必须原样带出去，
    # 不能只藏在参数默认值里——那是用户看不见的地方。
    assumptions.extend(str(a) for a in (task.extra.get("assumptions") or []))
    assumptions.append("点光源近似，不处理家具遮挡与二次反射的逐点分布")

    total_area = sum(r.area for r in rooms)
    total_fixtures = sum(r.layout.count for r in rooms)
    design_avg = sum(r.e_avg * r.area for r in rooms) / total_area
    direct_avg = sum(r.full_report.e_avg * r.area for r in rooms) / total_area
    worst_u0 = min(r.u0 for r in rooms)
    worst_u1 = min((r.unified_illuminance.u1 if r.unified_illuminance else r.uniformity.u1)
                   for r in rooms)
    e_min = min(r.e_min for r in rooms)
    e_max = max(r.e_max for r in rooms)

    if design_avg < room_target:
        all_warnings.append(
            f"预测平均照度 {design_avg:.1f} lx 低于目标 {room_target:.0f} lx"
            f"（向上取整后仍欠，检查光通量或利用系数）"
        )

    metrics = [
        Metric(name="fixture_count", value=float(total_fixtures), unit="盏"),
        Metric(name="rooms", value=float(len(rooms)), unit="间"),
        Metric(name="area", value=round(total_area, 2), unit="m2"),
        # UI 首屏要同时看到同一路径的 E_avg / E_min / U0；direct_avg 放到后面作审计。
        Metric(name="illuminance_avg", value=round(design_avg, 1), unit="lx", target=room_target),
        Metric(name="illuminance_min", value=round(e_min, 1), unit="lx"),
        Metric(name="uniformity_u0", value=round(worst_u0, 3), unit="", target=room_u0),
        Metric(name="illuminance_direct_avg", value=round(direct_avg, 1), unit="lx"),
        Metric(name="illuminance_max", value=round(e_max, 1), unit="lx"),
        Metric(name="uniformity_u1", value=round(worst_u1, 3), unit=""),
        Metric(name="room_index", value=round(rooms[0].room_index, 3), unit=""),
        Metric(name="utilization_factor", value=round(rooms[0].utilization_factor, 3), unit=""),
        Metric(name="uniformity_ok", value=1.0 if all(r.uniformity_ok for r in rooms) else 0.0, unit=""),
        Metric(name="compliant", value=1.0 if all(
            r.uniformity_ok and r.e_avg >= r.target_lux for r in rooms) else 0.0, unit=""),
    ]
    # LPD 是上限类指标，不能塞进 metric_targets_met（那里 target 一律当“下限”）。
    # 这里只报「最差的一间房」的实测值与对应现行值；有无判据由 check 决定。
    rated = [r for r in rooms
             if r.power_density is not None and r.lpd_current_limit is not None]
    if rated:
        worst = max(rated, key=lambda r: r.power_density / r.lpd_current_limit)
        metrics.append(Metric(name="power_density", value=round(worst.power_density, 2),
                              unit="W/m2"))
        metrics.append(Metric(name="lpd_current_limit", value=round(worst.lpd_current_limit, 2),
                              unit="W/m2"))
    return LayoutPlan(rooms=rooms, metrics=metrics, assumptions=assumptions, warnings=all_warnings)
