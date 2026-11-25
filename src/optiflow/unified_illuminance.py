"""把主照度与 U₀ 收成同一条计算路径。

口径统一不是校准：这里不调 UF、不改 margin、不引入修正系数。
做法是把直射网格的每个点乘维护系数，再加一个均匀的反射分量；反射分量取
「流明法总平均 − 直射维护平均」，因此最终 E_avg 仍落在原来的设计值上。
这只是可解释的均匀反射近似，不是物理辐射度解；等 IES/真机校准再替换。
"""
from __future__ import annotations

from dataclasses import dataclass
from .algo.uniformity import UniformityReport


@dataclass(frozen=True)
class UnifiedIlluminance:
    """同一路径下的 E_avg / E_min / E_max / U₀。"""

    e_avg: float
    e_min: float
    e_max: float
    u0: float
    u1: float
    reflected_lux: float
    maintenance_factor: float
    direct_avg: float
    direct_min: float
    direct_max: float
    path: str = "grid_direct_mf_plus_uniform_reflection"


def unify_illuminance(report: UniformityReport, predicted_avg_lumen: float,
                      maintenance_factor: float,
                      *, path: str = "grid_direct_mf_plus_uniform_reflection",
                      ) -> UnifiedIlluminance:
    """把直射网格报告收成一条可显示的口径。

    - 直射点先乘 MF；
    - 反射分量是均匀的：``max(0, 设计平均 − 直射维护平均)``；
    - E_avg/E_min/E_max 都加同一个反射分量，U0 严格等于 E_min/E_avg。
    """
    if maintenance_factor <= 0:
        raise ValueError(f"维护系数必须为正：{maintenance_factor}")
    direct_avg = report.e_avg * maintenance_factor
    direct_min = report.e_min * maintenance_factor
    direct_max = report.e_max * maintenance_factor
    e_avg = max(float(predicted_avg_lumen), direct_avg)
    reflected = max(0.0, e_avg - direct_avg)
    e_min = direct_min + reflected
    e_max = direct_max + reflected
    if e_avg <= 0:
        raise ValueError("统一照度路径的平均照度必须为正")
    return UnifiedIlluminance(
        e_avg=e_avg, e_min=e_min, e_max=e_max,
        u0=e_min / e_avg,
        u1=(e_min / e_max) if e_max > 0 else 0.0,
        reflected_lux=reflected,
        maintenance_factor=maintenance_factor,
        direct_avg=direct_avg,
        direct_min=direct_min,
        direct_max=direct_max,
        path=path,
    )


__all__ = ["UnifiedIlluminance", "unify_illuminance"]
