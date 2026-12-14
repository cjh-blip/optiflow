"""逐点照度法 —— 均匀度只能靠它算，光通量法结构上算不出来。

单盏灯对一个点的照度（点光源近似）：

    E = I(γ) · cos(γ) / d²  =  I(γ) · h / d³

其中 γ 是「灯具下射轴」与「灯具到该点方向」的夹角，h 是灯具距工作面的净高，
d 是灯具到该点的距离。多点照度 = 各灯贡献之和。

性能上有两个关键优化（都被真实跑爆过）：

1. 朗伯配光有闭式解：E = (Φ/π)·h²/(r²+h²)²，不必逐点算反三角函数。
   采样网格动辄上千点 x 几十盏灯，省掉三角函数是数量级的差别。
2. 墙体遮挡只在【凹多边形】房间才算。凸房间内任意两点连线必在室内，
   逐个采样判断纯属浪费（大房间会因此慢上几百倍）。

均匀度指标（EN 12464-1 口径）：U0 = E_min/E_avg，U1 = E_min/E_max。
注意 E_min 是【工作面上采样点】的最小值：网格越密、边距越小，U0 越低。
所以报告必须带采样参数，否则数字没法复现。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Sequence, Tuple

from ..geometry import point_in_polygon

if TYPE_CHECKING:  # pragma: no cover
    from ..lamp_library import Photometry

Point2 = Tuple[float, float]

# 遮挡判定已改为「线段与房间边求交」的精确算法（O(边数)），
# 原沿线段采样所用的 OCCLUSION_STEP / OCCLUSION_MAX_SAMPLES 随之退役。

#: 采样间距（米）
DEFAULT_SPACING = 0.25

#: 均匀度采样距墙边距（米）。EN 12464-1 的均匀度按「扣除边缘带」的工作面算。
DEFAULT_MARGIN = 0.5


def local_angles_with_tilt_scalar(
    dx: float,
    dy: float,
    h: float,
    c0_deg: float = 0.0,
    tilt_deg: float = 0.0,
) -> Tuple[float, float, float]:
    """将房间坐标偏移 (dx, dy, -h) 变换到灯具 C0/倾角局部球坐标 (gamma_deg, phi_deg, d)。"""
    d = math.sqrt(dx * dx + dy * dy + h * h)
    if d <= 0.0:
        return 0.0, 0.0, 0.0
    if abs(tilt_deg) < 1e-9:
        r = math.hypot(dx, dy)
        gamma = math.degrees(math.atan2(r, h))
        phi = (math.degrees(math.atan2(dy, dx)) - float(c0_deg)) % 360.0
        return gamma, phi, d
    psi = math.radians(float(c0_deg))
    cos_p, sin_p = math.cos(psi), math.sin(psi)
    u0 = dx * cos_p + dy * sin_p
    u90 = -dx * sin_p + dy * cos_p
    beta = math.radians(float(tilt_deg))
    cos_b, sin_b = math.cos(beta), math.sin(beta)
    v_down = u0 * sin_b + h * cos_b
    v_c0 = u0 * cos_b - h * sin_b
    v_c90 = u90
    gamma = math.degrees(math.atan2(math.hypot(v_c0, v_c90), v_down))
    phi = math.degrees(math.atan2(v_c90, v_c0)) % 360.0
    return gamma, phi, d


def local_angles_with_tilt_vec(
    dx,
    dy,
    h: float,
    c0_deg: float = 0.0,
    tilt_deg: float = 0.0,
):
    """纯 NumPy 向量化倾角光度角变换，返回 (theta_deg, phi_deg, d)。"""
    import numpy as np

    dx_a = np.asarray(dx, dtype=np.float64)
    dy_a = np.asarray(dy, dtype=np.float64)
    h_a = np.asarray(h, dtype=np.float64)
    d = np.sqrt(dx_a * dx_a + dy_a * dy_a + h_a * h_a)
    if abs(tilt_deg) < 1e-9:
        dh = np.hypot(dx_a, dy_a)
        theta = np.degrees(np.arctan2(dh, h_a))
        phi = np.mod(np.degrees(np.arctan2(dy_a, dx_a)) - float(c0_deg), 360.0)
        return theta, phi, d
    psi = math.radians(float(c0_deg))
    cos_p, sin_p = math.cos(psi), math.sin(psi)
    u0 = dx_a * cos_p + dy_a * sin_p
    u90 = -dx_a * sin_p + dy_a * cos_p
    beta = math.radians(float(tilt_deg))
    cos_b, sin_b = math.cos(beta), math.sin(beta)
    v_down = u0 * sin_b + h_a * cos_b
    v_c0 = u0 * cos_b - h_a * sin_b
    v_c90 = u90
    theta = np.degrees(np.arctan2(np.hypot(v_c0, v_c90), v_down))
    phi = np.mod(np.degrees(np.arctan2(v_c90, v_c0)), 360.0)
    return theta, phi, d


class Distribution:
    """配光。子类至少实现 intensity()，可覆盖 direct_illuminance() 求性能。"""

    def intensity(self, gamma_deg: float, c_plane_deg: float = 0.0) -> float:
        raise NotImplementedError

    def direct_illuminance(self, r: float, h: float) -> float:
        """水平距离 r、净高 h 处由本灯具单独产生的照度（lx）。"""
        d = math.hypot(r, h)
        if d <= 0.0:
            return 0.0
        cos_gamma = h / d
        gamma = math.degrees(math.atan2(r, h))
        return self.intensity(gamma) * cos_gamma / (d * d)

    def direct_illuminance_at(
        self,
        dx: float,
        dy: float,
        h: float,
        c0_deg: float = 0.0,
        tilt_deg: float = 0.0,
    ) -> float:
        """相对灯位水平偏移 (dx, dy)、净高 h、C0 朝向 c0_deg 与倾角 tilt_deg 处的直接照度（lx）。"""
        if abs(tilt_deg) < 1e-9:
            return self.direct_illuminance(math.hypot(dx, dy), h)
        if h <= 0.0:
            return 0.0
        gamma, phi, d = local_angles_with_tilt_scalar(dx, dy, h, c0_deg, tilt_deg)
        if d <= 0.0:
            return 0.0
        return self.intensity(gamma, phi) * (h / d) / (d * d)

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<{type(self).__name__}>"


class IesDistribution(Distribution):
    """基于真实 LM-63 IES 配光表的三维非对称插值配光（支持标量与 NumPy 向量化）。"""

    def __init__(self, photometry: "Photometry") -> None:
        import numpy as np

        self.photometry = photometry
        verts = tuple(float(v) for v in photometry.vertical_angles)
        horiz = tuple(float(h) for h in photometry.horizontal_angles)
        if not verts or not horiz or not photometry.candela:
            raise ValueError("Photometry 缺少垂直角、水平角或发光强度表")

        self._verts = np.asarray(verts, dtype=np.float64)
        cand = np.asarray(photometry.candela, dtype=np.float64)
        max_h = max(horiz)
        if len(horiz) == 1:
            self._sym_mode = "axial"
            self._horiz = np.asarray(horiz, dtype=np.float64)
            self._cand = cand
        elif max_h <= 90.0 + 1e-6:
            self._sym_mode = "quadrant"
            self._horiz = np.asarray(horiz, dtype=np.float64)
            self._cand = cand
        elif max_h <= 180.0 + 1e-6:
            self._sym_mode = "bilateral"
            self._horiz = np.asarray(horiz, dtype=np.float64)
            self._cand = cand
        else:
            self._sym_mode = "full"
            if horiz[-1] < 360.0 - 1e-6:
                self._horiz = np.asarray(horiz + (horiz[0] + 360.0,), dtype=np.float64)
                self._cand = np.vstack([cand, cand[0:1, :]])
            else:
                self._horiz = np.asarray(horiz, dtype=np.float64)
                self._cand = cand

    @classmethod
    def from_ies_file(cls, path: str | Path) -> "IesDistribution":
        from ..lamp_library import parse_ies_cached

        return cls(parse_ies_cached(path))

    @property
    def lumens(self) -> float:
        return float(self.photometry.lumens)

    @property
    def input_watts(self) -> Optional[float]:
        return self.photometry.input_watts

    def intensity_vectorized(self, theta_deg, phi_deg):
        """纯 NumPy 双线性插值 I(theta, phi)，支持任意广播形状。"""
        import numpy as np

        theta = np.asarray(theta_deg, dtype=np.float64)
        phi = np.asarray(phi_deg, dtype=np.float64)
        flat_t = theta.ravel()
        flat_p = np.mod(phi.ravel(), 360.0)

        if self._sym_mode == "axial":
            folded = np.full_like(flat_p, float(self._horiz[0]))
        elif self._sym_mode == "quadrant":
            p = np.where(flat_p > 180.0, 360.0 - flat_p, flat_p)
            folded = np.where(p > 90.0, 180.0 - p, p)
        elif self._sym_mode == "bilateral":
            folded = np.where(flat_p > 180.0, 360.0 - flat_p, flat_p)
        else:
            h0 = float(self._horiz[0])
            folded = np.where(flat_p < h0, flat_p + 360.0, flat_p)

        verts = self._verts
        horiz = self._horiz
        cand = self._cand
        v_min = float(verts[0])
        v_max = float(verts[-1])
        in_range = (flat_t >= v_min - 1e-9) & (flat_t <= v_max + 1e-9)

        if verts.size == 1:
            vi0 = np.zeros(flat_t.shape, dtype=np.intp)
            vi1 = vi0
            vf = np.zeros(flat_t.shape, dtype=np.float64)
        else:
            tc = np.clip(flat_t, v_min, v_max)
            vi0 = np.clip(np.searchsorted(verts, tc, side="right") - 1, 0, verts.size - 2)
            vi1 = vi0 + 1
            va = verts[vi0]
            vb = verts[vi1]
            vspan = vb - va
            vf = np.where(vspan > 0.0, (tc - va) / np.where(vspan > 0.0, vspan, 1.0), 0.0)

        if horiz.size == 1:
            hi0 = np.zeros(folded.shape, dtype=np.intp)
            hi1 = hi0
            hf = np.zeros(folded.shape, dtype=np.float64)
        else:
            hc = np.clip(folded, float(horiz[0]), float(horiz[-1]))
            hi0 = np.clip(np.searchsorted(horiz, hc, side="right") - 1, 0, horiz.size - 2)
            hi1 = hi0 + 1
            ha = horiz[hi0]
            hb = horiz[hi1]
            hspan = hb - ha
            hf = np.where(hspan > 0.0, (hc - ha) / np.where(hspan > 0.0, hspan, 1.0), 0.0)

        c00 = cand[hi0, vi0]
        c01 = cand[hi0, vi1]
        c10 = cand[hi1, vi0]
        c11 = cand[hi1, vi1]
        interp_v0 = c00 + (c01 - c00) * vf
        interp_v1 = c10 + (c11 - c10) * vf
        out = interp_v0 + (interp_v1 - interp_v0) * hf
        out = np.where(in_range, out, 0.0)
        return out.reshape(np.broadcast_shapes(theta.shape, phi.shape))

    def intensity(self, gamma_deg: float, c_plane_deg: float = 0.0) -> float:
        import numpy as np

        val = self.intensity_vectorized(np.array([gamma_deg]), np.array([c_plane_deg]))
        return float(val[0])

    def direct_illuminance_at(
        self,
        dx: float,
        dy: float,
        h: float,
        c0_deg: float = 0.0,
        tilt_deg: float = 0.0,
    ) -> float:
        if h <= 0.0:
            return 0.0
        gamma, phi, d = local_angles_with_tilt_scalar(dx, dy, h, c0_deg, tilt_deg)
        if d <= 0.0:
            return 0.0
        return self.intensity(gamma, phi) * (h / d) / (d * d)


@dataclass(frozen=True)
class Lambertian(Distribution):
    """半球朗伯配光：I(γ) = (Φ/π)·cos(γ)。

    总光通量校验：∫I dΩ = 2π·(Φ/π)·∫cosγ·sinγ dγ = Φ，正好等于灯具光通量。
    真实 LED 面板不是纯朗伯（边缘更亮/更暗都有），拿它算均匀度是【近似】，
    报告里必须注明；要精确就换 IES 实测配光。
    """

    flux: float

    def __post_init__(self) -> None:
        if self.flux <= 0:
            raise ValueError(f"光通量必须为正：{self.flux}")

    def intensity(self, gamma_deg: float, c_plane_deg: float = 0.0) -> float:
        if gamma_deg < 0 or gamma_deg > 90.0:
            return 0.0  # 下射型：上半球不发光
        return (self.flux / math.pi) * math.cos(math.radians(gamma_deg))

    def direct_illuminance(self, r: float, h: float) -> float:
        """闭式解：E = (Φ/π)·h²/(r²+h²)²。等价于 I(γ)cos(γ)/d²，但没有三角函数。"""
        d2 = r * r + h * h
        return (self.flux / math.pi) * h * h / (d2 * d2)


@dataclass(frozen=True)
class PhotoFixture:
    """计算用的灯具：位置 + 距【工作面】的净高 + 配光 + 可选朝向/倾角/调光/功率/角色。"""

    x: float
    y: float
    height: float
    distribution: Distribution
    c0_deg: float = 0.0
    dimming: float = 1.0
    power_w: Optional[float] = None
    group_id: Optional[str] = None
    label: str = ""
    tilt_deg: float = 0.0
    role: str = "general"

    def __post_init__(self) -> None:
        if self.height <= 0:
            raise ValueError(f"灯具距工作面的净高必须为正：{self.height}")
        if not (0.0 <= float(self.dimming) <= 1.0):
            raise ValueError(f"调光系数 dimming 必须在 [0, 1] 之间：{self.dimming}")
        if self.power_w is not None and float(self.power_w) < 0.0:
            raise ValueError(f"单灯功率不能为负：{self.power_w}")
        if not (-90.0 <= float(self.tilt_deg) <= 90.0):
            raise ValueError(f"竖直倾角 tilt_deg 必须在 [-90, 90] 度之间：{self.tilt_deg}")


# 射线法提到 optiflow/geometry.py（适配器也要用，不能再各自实现一份）


def is_convex(polygon: Sequence[Point2]) -> bool:
    """多边形是否凸。凸房间内任意两点连线必在室内，遮挡判断可以整段跳过。"""
    ring = list(polygon)
    if len(ring) < 3:
        return False
    if ring[0] == ring[-1]:
        ring = ring[:-1]
    n = len(ring)
    if n < 3:
        return False
    signs = set()
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        x3, y3 = ring[(i + 2) % n]
        cross = (x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2)
        if abs(cross) > 1e-12:
            signs.add(cross > 0)
        if len(signs) > 1:
            return False
    return True


def _segment_blocked(ax: float, ay: float, bx: float, by: float,
                     polygon: Sequence[Point2]) -> bool:
    """灯具到计算点的水平连线是否被墙挡住（中途离开房间即视为挡光）。

    只在凹房间需要调用。点光源 + 凸房间时，连线必在室内，光路上没有墙。

    判定用「线段与房间边求交」的精确算法：连线上存在落在线段内部（非端点）的
    边界交点 → 挡光。原先的实现是沿线段按 OCCLUSION_STEP 采样 + 点在多边形内
    判定，两者语义等价，但采样法在复杂多边形上是 O(采样点×边数)，慢两个数量级
    （2026-10-08 实测：17 顶点房间单次 evaluate 12.1 s，求交法后 <1 s）。
    """
    ring = list(polygon)
    if len(ring) < 3:
        return False
    if ring[0] != ring[-1]:
        ring = ring + [ring[0]]
    abx, aby = bx - ax, by - ay
    eps = 1e-9
    for (cx, cy), (dx, dy) in zip(ring, ring[1:]):
        cdx, cdy = dx - cx, dy - cy
        denom = abx * cdy - aby * cdx
        if abs(denom) < 1e-12:
            continue  # 平行（含共线）：此情形对结果的影响可忽略
        acx, acy = cx - ax, cy - ay
        t = (acx * cdy - acy * cdx) / denom
        if t <= eps or t >= 1.0 - eps:
            continue  # 交点落在连线端点（灯/计算点贴边）：不算挡光
        s = (acx * aby - acy * abx) / denom
        if -eps <= s <= 1.0 + eps:
            return True
    return False


def point_illuminance(px: float, py: float, fixtures: Sequence[PhotoFixture],
                      walls: Optional[Sequence[Point2]] = None) -> float:
    """工作面上一点的总照度（lx）= 各灯贡献之和（含调光、C0 朝向与竖直倾角）。walls 非空时剔除被墙挡住的灯。"""
    total = 0.0
    for f in fixtures:
        if f.dimming <= 0.0:
            continue
        if walls is not None and _segment_blocked(f.x, f.y, px, py, walls):
            continue
        tilt = float(getattr(f, "tilt_deg", 0.0) or 0.0)
        if abs(tilt) >= 1e-9:
            val = f.distribution.direct_illuminance_at(
                px - f.x, py - f.y, f.height, f.c0_deg, tilt,
            )
        else:
            val = f.distribution.direct_illuminance_at(
                px - f.x, py - f.y, f.height, f.c0_deg,
            )
        total += float(f.dimming) * val
    return total


def distance_to_boundary(px: float, py: float, polygon: Sequence[Point2]) -> float:
    """点到多边形边界的最短距离（米）。点在多边形外时也返回正值（不区分内外）。"""
    if len(polygon) < 2:
        return float("inf")
    best = float("inf")
    ring = list(polygon)
    if ring[0] != ring[-1]:
        ring = ring + [ring[0]]
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy
        if seg2 == 0:
            t = 0.0
        else:
            t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg2))
        cx, cy = x1 + t * dx, y1 + t * dy
        best = min(best, math.hypot(px - cx, py - cy))
    return best


def sampling_grid(polygon: Sequence[Point2], spacing: float = DEFAULT_SPACING,
                  margin: float = DEFAULT_MARGIN) -> List[Point2]:
    """按网格采样工作面：落在房间内、且距墙不小于 margin 的点。

    margin 不是可有可无的装饰——EN 12464-1 规定的均匀度是按「扣除边缘带」的工作面算的，
    贴墙的点照度极低，算进去 U0 会毫无意义地掉下来。
    """
    if spacing <= 0:
        raise ValueError(f"采样间距必须为正：{spacing}")
    if margin < 0:
        raise ValueError(f"边距不能为负：{margin}")
    if len(polygon) < 3:
        raise ValueError(f"多边形至少需要 3 个顶点，实际 {len(polygon)}")

    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    nx = int(math.floor((max(xs) - min(xs)) / spacing)) + 1
    ny = int(math.floor((max(ys) - min(ys)) / spacing)) + 1
    pts: List[Point2] = []
    for i in range(nx + 1):
        for j in range(ny + 1):
            px = min(xs) + i * spacing
            py = min(ys) + j * spacing
            if px > max(xs) or py > max(ys):
                continue
            if not point_in_polygon(px, py, polygon):
                continue
            if margin > 0 and distance_to_boundary(px, py, polygon) < margin - 1e-9:
                continue
            pts.append((px, py))
    return pts


@dataclass
class UniformityReport:
    """逐点法结果。采样参数一并带上，否则数字不可复现。"""

    e_avg: float
    e_min: float
    e_max: float
    u0: float
    u1: float
    sample_count: int
    spacing: float
    margin: float
    samples: List[Tuple[float, float, float]] = field(default_factory=list)

    def to_metrics(self) -> List[Tuple[str, float, str]]:
        return [
            ("illuminance_avg", self.e_avg, "lx"),
            ("illuminance_min", self.e_min, "lx"),
            ("illuminance_max", self.e_max, "lx"),
            ("uniformity_u0", self.u0, ""),
            ("uniformity_u1", self.u1, ""),
        ]


def uniformity_report(samples: Sequence[Tuple[float, float, float]],
                      spacing: float, margin: float) -> UniformityReport:
    """把 (x, y, E) 采样点汇总成均匀度报告。"""
    if not samples:
        raise ValueError("没有采样点，无法给出均匀度——请检查房间轮廓与边距设置")
    values = [e for _x, _y, e in samples]
    e_avg = sum(values) / len(values)
    e_min = min(values)
    e_max = max(values)
    if e_avg <= 0:
        raise ValueError(f"平均照度为 {e_avg}，均匀度无意义（检查灯具光通量与布灯）")
    return UniformityReport(
        e_avg=e_avg, e_min=e_min, e_max=e_max,
        u0=e_min / e_avg,
        u1=(e_min / e_max) if e_max > 0 else 0.0,
        sample_count=len(values), spacing=spacing, margin=margin,
        samples=list(samples),
    )


def evaluate(polygon: Sequence[Point2], fixtures: Sequence[PhotoFixture],
             spacing: float = DEFAULT_SPACING, margin: float = DEFAULT_MARGIN,
             occlusion: bool = True) -> UniformityReport:
    """一次算完：采样 → 逐点照度 → 均匀度报告。

    凸房间自动跳过墙体遮挡判断（几何上不可能挡光，算了纯属浪费）。
    """
    pts = sampling_grid(polygon, spacing=spacing, margin=margin)
    walls = polygon if (occlusion and not is_convex(polygon)) else None
    samples = [(x, y, point_illuminance(x, y, fixtures, walls=walls)) for x, y in pts]
    return uniformity_report(samples, spacing=spacing, margin=margin)
