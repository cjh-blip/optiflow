"""给定灯位：外部坐标 → TaskSpec Fixture → 预测指标。

本轮只铺数据通路，不驱动 DIALux：
- `fixtures_from_selection` 把 SelectionSnapshot 的 placements 变成 TaskSpec.fixtures；
- `evaluate_given_layout` 用同一套逐点法算 U0/E/LPD，保证同一套坐标跑两遍结果一致；
- STF 由 `adapters.dialux.adapter` / `stf` 从 fixtures 落盘，坐标与旋转原样保留。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .algo import standards
from .algo.lumen import average_illuminance, room_index, uf_lookup
from .algo.uniformity import Lambertian, PhotoFixture, evaluate
from .geometry import point_in_polygon, polygon_area
from .ir import Fixture, Point, TaskSpec
from .run_manifest import SelectionSnapshot
from .u0_calibration import DIALux_U0_CALIBRATION
from .unified_illuminance import unify_illuminance
from .illuminance_calibration import DIALux_ILLUMINANCE_CALIBRATION


def fixtures_from_selection(selection: SelectionSnapshot, *,
                            id_prefix: str = "given",
                            default_z: float | None = None) -> List[Fixture]:
    """外部给定灯位 → Fixture 列表；algorithm 来源没有 placements，直接报错。"""
    if selection.layout_source != "external":
        raise ValueError("selection.layout_source 不是 external，没有给定灯位可转换")
    selection.validate_layout()
    if not selection.placements:
        raise ValueError("selection.placements 为空")

    out: List[Fixture] = []
    for i, p in enumerate(selection.placements, start=1):
        rot = [float(v) for v in (p.rotation or [0.0, 0.0, 0.0])]
        if len(rot) != 3:
            raise ValueError(f"第 {i} 个灯位 rotation 不是 3 个数：{p.rotation}")
        z = float(p.z) if p.z is not None else (float(default_z) if default_z is not None else 0.0)
        out.append(Fixture(
            id=f"{id_prefix}-{i:03d}",
            name=p.name or p.sku or f"给定灯位{i}",
            position=Point(x=float(p.x), y=float(p.y), z=z),
            rotation=rot[2],
            properties={
                "rot_x": rot[0], "rot_y": rot[1], "rot_z": rot[2],
                "given": 1.0,
            },
        ))
    return out


def evaluate_given_layout(task: TaskSpec, fixtures: Sequence[Fixture], *,
                          flux_per_fixture: Optional[float] = None,
                          maintenance_factor: Optional[float] = None,
                          spacing: float = 0.25,
                          margin: float = 0.5) -> Dict[str, Any]:
    """固定灯位下的预测指标。只做单房间；多房间请逐间调用。

    与 `plan_layout` 同口径：流明法算平均照度，逐点法（仅直射、朗伯近似）算 U0。
    同一套 fixtures 跑两遍结果完全一致，没有随机项。
    """
    if len(task.spaces) != 1:
        raise ValueError(f"给定灯位评估当前只支持单房间，读到 {len(task.spaces)} 间")
    space = task.spaces[0]
    if space.geometry.kind != "room":
        raise ValueError(f"空间 {space.id} 不是 room")
    if space.geometry.height is None:
        raise ValueError(f"空间 {space.id} 缺 geometry.height")

    if flux_per_fixture is None:
        flux_per_fixture = task.extra.get("flux")
    if flux_per_fixture is None:
        for f in fixtures:
            if "flux" in f.properties:
                flux_per_fixture = f.properties["flux"]
                break
    if flux_per_fixture is None:
        raise ValueError("缺少单灯光通量：请在 task.extra['flux'] 或 fixtures[].properties['flux'] 给出")

    polygon = [(p.x, p.y) for p in space.geometry.outline]
    if len(polygon) < 3:
        raise ValueError(f"空间 {space.id} 轮廓不足 3 点")
    area = polygon_area(polygon)
    if area <= 0:
        raise ValueError(f"空间 {space.id} 面积非正：{area}")

    work_plane = float(space.work_plane if space.work_plane is not None else 0.75)
    hide = float(space.geometry.height) - work_plane
    if hide <= 0:
        raise ValueError(f"空间 {space.id} 净高 {space.geometry.height} 不高于工作面 {work_plane}")

    inside = [f for f in fixtures
              if point_in_polygon(f.position.x, f.position.y, polygon)]
    flux = float(flux_per_fixture)
    photo = [PhotoFixture(x=f.position.x, y=f.position.y, height=hide,
                          distribution=Lambertian(flux)) for f in inside]
    if not photo:
        raise ValueError("给定灯位没有一个落在房间轮廓内")
    report = evaluate(polygon, photo, spacing=spacing, margin=margin)

    k = room_index(
        max(x for x, _ in polygon) - min(x for x, _ in polygon),
        max(y for _, y in polygon) - min(y for _, y in polygon),
        float(space.geometry.height), work_plane)
    ceiling_r = float(space.reflectance.get("ceiling", 0.70))
    wall_r = float(space.reflectance.get("wall", 0.50))
    uf = uf_lookup(k, ceiling_r, wall_r)
    mf = float(maintenance_factor if maintenance_factor is not None
               else task.extra.get("maintenance_factor", 0.80))
    predicted = average_illuminance(len(inside), flux, uf, area, mf)
    unified = unify_illuminance(report, predicted, mf)

    power_per = None
    for f in inside:
        if "power" in f.properties:
            power_per = float(f.properties["power"])
            break
    power_source = "fixture.properties.power" if power_per is not None else "derived_100lm_per_w"
    if power_per is None:
        power_per = flux / 100.0
    power_density = len(inside) * power_per / area

    std = standards.lookup(space.room_type)
    lpd_limit = std.lpd_current if std is not None else None
    return {
        "fixture_count": len(inside),
        "positions": [(f.position.x, f.position.y, f.position.z) for f in inside],
        "rotations": [(f.properties.get("rot_x", 0.0),
                       f.properties.get("rot_y", 0.0),
                       f.properties.get("rot_z", 0.0)) for f in inside],
        "u0": unified.u0,
        "illuminance_min": unified.e_min,
        "illuminance_max": unified.e_max,
        "illuminance_avg": unified.e_avg,
        "illuminance_direct_avg": report.e_avg,
        # 直射原始值单独留档；不要把 e_min_direct 当同口径结果。
        "u0_direct": report.u0,
        "illuminance_min_direct": report.e_min,
        "room_index": k,
        "utilization_factor": uf,
        "maintenance_factor": mf,
        "power_per_fixture_w": power_per,
        "power_source": power_source,
        "power_density": power_density,
        "lpd_current_limit": lpd_limit,
        "lpd_compliant": (power_density <= lpd_limit) if lpd_limit is not None else None,
        # 单例校准记录，跟着给定灯位评估一起走；不是修正系数。
        "u0_calibration": dict(DIALux_U0_CALIBRATION),
        # 照度链路校准与 U0 分开，不能合并成一个「校准」。
        "illuminance_calibration": dict(DIALux_ILLUMINANCE_CALIBRATION),
    }


__all__ = ["fixtures_from_selection", "evaluate_given_layout"]
