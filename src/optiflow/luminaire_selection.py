"""选灯：反推 + 筛库 → 候选 + 照度校核（Task 2）。

链路：`light_selection.backcalc` 算单灯目标光通量 → `luminaire_library` 按目标挑候选
→ 本模块用候选的**真实 IES 配光**把「这盏灯装进这个房间大概多少 lx」算出来。

数据源查找顺序（找不到就报人话错误，不静默返回空候选）：

1. 显式 ``index_path``（旧式 38 条清单，list 格式）
2. 环境变量 ``GUANGSHU_LUM_INDEX``
3. 包内 ``data/luminaire_index.json``
4. **仓库内置灯库** ``assets/ies/lamp_library.json``（v1 起的默认：开箱即用）
5. 都没有 → ValueError，点名缺哪个文件、怎么补

照度的算法是**直射分量**：按 IES 逐点积分 ``E = Σ I(θ,φ)·cosθ / r²``，
不含墙面/顶棚反射，所以数值**系统性偏低**于 DIALux 的稳态结果，用于比型号之间的
相对高下，不用于验收数字。这一点在 ``predicted.method`` 与 ``evidence`` 里写明；
某款灯的 IES 读不了时，退化成流明法（``lumen_method_flux_only``）并如实标注，
绝不假装算过配光。

灯数（count）是选灯的硬前提，而且口径是「图纸给定，不是面积估」：
目标照度只用于反推单灯光通下限（筛型号）和最终达标判定；N 不参与重算。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from optiflow.lamp_library import library_stats, load_lamp_library
from optiflow.light_selection import DEFAULT_CU, DEFAULT_MF, backcalc, lumen_method_lux
from optiflow.luminaire_library import (
    LuminaireRecord,
    from_lamp_library,
    load_index,
    select_candidates,
)

_INDEX_ENV = "GUANGSHU_LUM_INDEX"
_PACKAGED_INDEX = Path(__file__).resolve().parent / "data" / "luminaire_index.json"

#: 缺省层高（吊顶下沿到地面）与工作面高度：给的是工程常见值，且逐次显式标注「用了缺省」
DEFAULT_CEILING_M = 2.8
DEFAULT_WORKPLANE_M = 0.75

EVIDENCE_METHOD = {
    "ies_direct": ("逐点直射照度 E=Σ I(θ,φ)·cosθ/r²，配光取自厂商 IES 实测文件；"
                   "不含反射分量，数值低于 DIALux 稳态结果"),
    "lumen_method_flux_only": ("流明法 E=n·Φ·CU·MF/A，只用光通量、不用配光；"
                              "该款 IES 不可用时的降级路径"),
}


def _resolve_source(index_path: Optional[str],
                   lamp_lib: Optional[str]) -> Tuple[List[LuminaireRecord], str, str, Dict[str, Any]]:
    """定位候选来源，返回 (记录, 出处, 来源类型, 附带状态)。"""
    if index_path:
        p = Path(index_path)
        if not p.exists():
            raise ValueError(f"灯具库索引不存在：{p}")
        return load_index(p), str(p), "index", {}
    env = os.environ.get(_INDEX_ENV)
    if env:
        p = Path(env)
        if not p.exists():
            raise ValueError(f"环境变量 {_INDEX_ENV} 指向的灯具库索引不存在：{p}")
        return load_index(p), str(p), "index", {}
    if _PACKAGED_INDEX.exists():
        return load_index(_PACKAGED_INDEX), str(_PACKAGED_INDEX), "index", {}

    lib, why = load_lamp_library(lamp_lib)
    if lib is None:
        raise ValueError(
            "需要先导入灯具库索引：内置灯库也不可用（"
            f"{why}）。可用 index_path 指定旧式清单，或设 {_INDEX_ENV}，"
            f"或补齐 {_PACKAGED_INDEX}"
        )
    return (from_lamp_library(lib), str(lib.get("origin")), "lamp_library",
            library_stats(lib))


def _layout(count: int, room_w: float, room_l: float) -> List[Tuple[float, float]]:
    """把 count 盏灯排成近方形阵列，返回每盏灯的中心坐标（米）。"""
    nx = max(1, math.ceil(math.sqrt(count * room_w / room_l)))
    ny = max(1, math.ceil(count / nx))
    pts: List[Tuple[float, float]] = []
    for j in range(ny):
        for i in range(nx):
            if len(pts) >= count:
                return pts
            pts.append(((i + 0.5) * room_w / nx, (j + 0.5) * room_l / ny))
    return pts


def estimate_illuminance(
    rec: LuminaireRecord,
    *,
    count: int,
    room_w_m: float,
    room_l_m: float,
    mount_h_m: float,
    work_h_m: float = DEFAULT_WORKPLANE_M,
    grid: int = 9,
    cu: Optional[float] = None,
    mf: Optional[float] = None,
) -> Dict[str, Any]:
    """算「这盏灯 × N 盏 × 这个房间」的工作面照度估计。

    有 IES 就走逐点直射积分，没有就降级流明法并写明原因——两条路都带 ``method``。
    """
    if count < 1:
        raise ValueError(f"灯数至少为 1（收到 count={count!r}）")
    if room_w_m <= 0 or room_l_m <= 0:
        raise ValueError(f"房间尺寸必须为正（收到 {room_w_m!r} × {room_l_m!r} m）")
    if mount_h_m <= work_h_m:
        raise ValueError(
            f"安装高度必须高于工作面（收到 mount_h={mount_h_m!r} m、work_h={work_h_m!r} m）")

    area = room_w_m * room_l_m
    cu_v = DEFAULT_CU if cu is None else float(cu)
    mf_v = DEFAULT_MF if mf is None else float(mf)
    base = {"count": count, "room": {"w_m": round(room_w_m, 3), "l_m": round(room_l_m, 3),
                                     "area_m2": round(area, 3)},
            "mount_h_m": mount_h_m, "workplane_h_m": work_h_m,
            "beam_angle_deg": rec.beam_angle_deg}

    ph = rec.photometry
    if ph is None:
        flux = rec.flux_used()
        if flux is None:
            return {**base, "method": "unavailable", "e_avg_lux": None,
                    "uniformity": None,
                    "reason": ("该款没有可用配光，且连光通量都没有（flux_lm 与 "
                               "flux_lm_photometric 皆空），算不出照度")}
        return {**base, "method": "lumen_method_flux_only",
                "e_avg_lux": round(lumen_method_lux(flux, count, area, cu_v, mf_v), 1),
                "uniformity": None, "cu": cu_v, "mf": mf_v,
                "reason": (f"IES 不可用（{rec.ies_status or '索引未给配光'}）；"
                           "退化为流明法，只用光通量，没有用配光")}

    h = mount_h_m - work_h_m
    plan = _layout(count, room_w_m, room_l_m)
    xs = [(i + 0.5) * room_w_m / grid for i in range(grid)]
    ys = [(j + 0.5) * room_l_m / grid for j in range(grid)]
    samples: List[float] = []
    for py in ys:
        for px in xs:
            acc = 0.0
            for lx, ly in plan:
                dx, dy = px - lx, py - ly
                d2 = dx * dx + dy * dy + h * h
                if d2 <= 0:
                    continue
                r = math.sqrt(d2)
                cos_v = h / r
                theta = math.degrees(math.acos(min(1.0, cos_v)))
                phi = math.degrees(math.atan2(dy, dx)) % 360.0
                acc += ph.intensity(theta, phi) * cos_v / d2
            samples.append(acc)
    avg = sum(samples) / len(samples)
    e_min, e_max = min(samples), max(samples)
    return {**base, "method": "ies_direct",
            "e_avg_lux": round(avg, 1), "e_min_lux": round(e_min, 1),
            "e_max_lux": round(e_max, 1),
            "uniformity": round(e_min / avg, 3) if avg > 0 else None,
            "grid": grid, "layout": {"nx": len({p[0] for p in plan}), "ny": len({p[1] for p in plan})},
            "flux_lm_photometric": ph.lumens}


def select_for_room(
    *,
    area_m2: float,
    target_lux: float,
    count: Optional[int] = None,
    cct_k: Optional[int] = None,
    max_power_w: Optional[float] = None,
    cu: Optional[float] = None,
    mf: Optional[float] = None,
    lpd_cap: Optional[float] = None,
    index_path: Optional[str] = None,
    lamp_lib: Optional[str] = None,
    room_w_m: Optional[float] = None,
    room_l_m: Optional[float] = None,
    ceiling_h_m: Optional[float] = None,
    workplane_h_m: float = DEFAULT_WORKPLANE_M,
    limit: int = 5,
) -> Dict[str, Any]:
    """按房间参数挑灯具候选，并给出每款候选的照度估计。

    返回 `{candidates, backcalc, state, evidence}`。`state.area_m2` 回显给界面，
    用于判断「用户改了面积但没重选」（Review Focus ⑤）。
    每款候选自带 ``predicted``：换灯就换数字，不用另点一次。
    """
    area = float(area_m2)
    records, origin, source_kind, stats = _resolve_source(index_path, lamp_lib)
    calc = backcalc(area_m2=area, target_lux=target_lux, cu=cu, mf=mf,
                    lpd_cap=lpd_cap, count=count)
    per_lamp = calc.get("per_lamp") or {}
    flux = per_lamp.get("flux_lm")
    if not flux:
        raise ValueError("选灯需要灯数：请给出 count（可先用 plan.light_backcalc 反推灯数区间）")

    candidates = select_candidates(
        records,
        per_lamp_flux_lm=float(flux),
        cct_k=cct_k,
        max_power_w=max_power_w,
        limit=limit,
    )

    # ---- 房间几何：只给面积时按方形假设，并把这个假设一路标到 evidence ----
    assumed_square = room_w_m is None and room_l_m is None
    if assumed_square:
        room_w = room_l = math.sqrt(area)
    else:
        room_w = float(room_w_m) if room_w_m is not None else math.sqrt(area)
        room_l = float(room_l_m) if room_l_m is not None else area / room_w
    ceil_h = float(ceiling_h_m) if ceiling_h_m is not None else DEFAULT_CEILING_M
    ceiling_is_default = ceiling_h_m is None

    by_id = {r.id: r for r in records}
    for cand in candidates:
        rec = by_id.get(cand["id"])
        if rec is None:
            cand["predicted"] = {"method": "unavailable",
                                 "reason": "候选在记录表里找不到（内部不一致）"}
            continue
        cand["predicted"] = estimate_illuminance(
            rec, count=int(count), room_w_m=room_w, room_l_m=room_l, mount_h_m=ceil_h,
            work_h_m=workplane_h_m, cu=cu, mf=mf)

    usable = [c["predicted"]["e_avg_lux"] for c in candidates
              if isinstance(c.get("predicted"), dict) and c["predicted"].get("e_avg_lux")]
    methods = sorted({c["predicted"]["method"] for c in candidates
                      if isinstance(c.get("predicted"), dict)})

    return {
        "candidates": candidates,
        "backcalc": calc,
        "state": {
            "area_m2": area,
            "target_lux": float(target_lux),
            "count": int(count) if count is not None else None,
            "cct_k": cct_k,
            "per_lamp_flux_lm": float(flux),
            "index": origin,
            "index_source": source_kind,
            "index_size": len(records),
            "library": stats,
            "room": {"w_m": round(room_w, 3), "l_m": round(room_l, 3),
                     "assumed_square": assumed_square,
                     "ceiling_h_m": ceil_h, "ceiling_is_default": ceiling_is_default,
                     "workplane_h_m": workplane_h_m},
            "predicted_methods": methods,
            "predicted_lux_range": [min(usable), max(usable)] if usable else None,
        },
        "evidence": {
            "inputs": {
                "area_m2": area_m2, "target_lux": target_lux, "count": count,
                "cct_k": cct_k, "max_power_w": max_power_w, "limit": limit,
                "index_path": index_path, "lamp_lib": lamp_lib,
                "room_w_m": room_w_m, "room_l_m": room_l_m,
                "ceiling_h_m": ceiling_h_m, "workplane_h_m": workplane_h_m,
            },
            "index": origin,
            "rank_rule": ("色温/功率硬筛，光通量差距排序（额定 Φ 优先，其次 IES 配光积分 Φ）；"
                          "索引两条都没有时按功率升序"),
            "methods": {m: EVIDENCE_METHOD.get(m, m) for m in methods},
            "assumptions": {
                "square_room": ("只给了面积，按等面积方形布置；给 room_w_m/room_l_m 可消掉这条假设"
                                if assumed_square else None),
                "ceiling_h": ("未给 ceiling_h_m，用工程常见缺省 2.8 m" if ceiling_is_default else None),
                "layout": "灯具按近方形阵列均布；灯位是估算起点，不是施工图定位",
            },
        },
    }
