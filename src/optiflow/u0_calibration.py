"""U0 算法口径的单例校准记录。

校准样本：DIALux 演示房 9.57 × 12.97 × 3.0 m，36 盏 OPPLE 面板灯，
工作面 0.85 m，维护系数 0.80。坐标取自 `dialux-d90a5afe.stf`，与
DIALux 实算的 U0 0.68 同坐标、同工作面。

结果：算法 U0 0.6836，DIALux 0.68，算法减 DIALux = +0.0036。
这一个样本不能证明算法在所有房型上都不偏，也不能拿它当修正系数；
它只说明「U0 低一律归因于算法保守」不成立。换房型、换配光仍要实算。
"""
from __future__ import annotations

from typing import Any, Dict

DIALux_U0_CALIBRATION: Dict[str, Any] = {
    "case": "DIALux d90a5afe / 36 盏 OPPLE 面板灯",
    "room_m": [9.57, 12.97, 3.0],
    "work_plane_m": 0.85,
    "maintenance_factor": 0.80,
    "algorithm_u0": 0.6836,
    "dialux_u0": 0.68,
    "algorithm_minus_dialux": 0.0036,
    "source": (
        "D:/光枢/02_真机与DIALux/历史重写前备份_20261027/"
        "OptiFlow-pre-rewrite-20261027/build/dialux/dialux-d90a5afe.stf；"
        "照明优化/_dwg_analysis/执行日志_20261006_SOP复跑.md: 714 lx / U0 0.68"
    ),
    "note": (
        "单例校准，不是修正系数；算法 U0 仍为逐点法仅直射、朗伯近似。"
        "不能据此把 U0 不达标写成设计不达标，也不能外推到 208 的 17 点异形房。"
    ),
    # 补充交叉核对（不是主校准）：208 同坐标 28 灯位，DIALux 实算 U0 0.38。
    # U0 是比值，不随光通量变；同一组坐标下算法 0.4403，仍高于 DIALux。
    "cross_check_208_28": {
        "case": "208 aligned_luminaire_coordinates 28 灯位",
        "work_plane_m": 0.75,
        "algorithm_u0": 0.4403,
        "dialux_u0": 0.38,
        "algorithm_minus_dialux": 0.0603,
        "source": "交付_报告规范_20261011.md:61（856 lx / U0 0.38，28 灯 / 0.75 m）",
        "note": "同一 208 房型与坐标；算法仍高于 DIALux，不是偏低。"
    },
}


def calibration_assumption() -> str:
    """给 LayoutPlan.assumptions 的一句话，必须带样本与偏差。"""
    return (
        "U0 口径校准（单例）：同一组 36 盏 OPPLE 坐标（9.57×12.97×3.0 m，"
        "工作面 0.85 m）算法 U0=0.6836，DIALux 实算 0.68，偏差 +0.0036；"
        "U0 不达标只能写「算法口径下不达标」，不能写「设计不达标」。"
        "补充 208 同坐标 28 灯位：算法 0.4403 vs DIALux 0.38，偏差 +0.0603。"
        "单例不外推，208 异形房仍需 DIALux 实算"
    )


def calibration_metric_status() -> str:
    """给 RoomPlan.metric_status 的短状态，报告里能一眼看到。"""
    return "single_case:+0.0036"


__all__ = ["DIALux_U0_CALIBRATION", "calibration_assumption", "calibration_metric_status"]
