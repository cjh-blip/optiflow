"""运行清单：一次工作流运行是什么、走到哪、产出了什么、凭什么可信。

为什么不能只靠 JobStore：

- JobStore 存的是「任务快照」，回答 status 够用；它回答不了「这次运行用了哪份输入、
  谁确认了什么、选的是哪款灯、产物哈希是多少、这个数是预估还是 DIALux 实算」。
- JobStore 的字段是有限集合，往里加运行语义会把「通用任务」和「照明工作流」
  搅成一层。RunManifest 是运行的身份与证据链，JobStore 继续只做任务快照。

一次运行一个目录：``<业务根>/runs/<run_id>/manifest.json``，产物放同目录的
``artifacts/`` 下。清单里每个产物都记 ``path + bytes + sha256 + source``，
下载按 key 走白名单，不接受调用方给路径。

来源语义（2026-11-24 定死，趁还没有下游依赖）：

- ``estimated``：算法预估，未进 DIALux；
- ``dialux_report``：DIALux 实算报表，唯一的「实测」证据；
- ``report``：由上述数据生成的报告文档，本身不证明实测；
- ``delivery``：交付包，只有 ``dialux_report`` 在场时才允许出现；
- ``input``：输入或解析产物。

``delivered`` 只能由非 stale 的 ``dialux_report`` 触发。``actual_lux`` 这类
「看起来像实测」的字段不再从预测值直接命名，预测就是 ``estimated_lux``。

版本纪律与 project_store 一致：读到不认识的 schema_version 一律报错，
不猜、不静默升级。旧记录能读就读，读不懂就说清楚。
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set

from pydantic import BaseModel, Field

from .fsutil import (
    atomic_write_bytes,
    current_process_started_at,
    sha256_bytes,
    sha256_file,
)

#: 清单格式版本。字段含义变化时 +1。
SCHEMA_VERSION = 2

#: 业务根下的运行目录名。
RUNS_DIR = "runs"

#: 给定灯位重复坐标阈值（米）。小于它按叠点处理，不允许静默通过。
DUPLICATE_POSITION_TOLERANCE_M = 0.05

#: 每个运行目录里的清单文件名。
MANIFEST_NAME = "manifest.json"

#: 单实例后端锁文件名（落在 runs/ 下，防止第二个服务误标在途运行为 interrupted）。
SERVER_LOCK_NAME = ".server.lock"

#: 产物子目录名。
ARTIFACTS_DIR = "artifacts"


def _pid_is_alive(pid: int) -> bool:
    """只读检查给定 PID 是否仍存活（纯 stdlib，不拉起任何控制台子进程）。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            process_query_limited = 0x1000
            still_active = 259
            err_access_denied = 5

            handle = k32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                return ctypes.get_last_error() == err_access_denied
            try:
                code = wintypes.DWORD(0)
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == still_active
            finally:
                k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _active_server_lock_pid(root: Path) -> Optional[int]:
    """若 runs/.server.lock 记录着另一个仍存活的后端进程，返回其 PID；否则返回 None。"""
    lock_path = root / SERVER_LOCK_NAME
    if not lock_path.is_file():
        return None
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("active", True):
        return None
    pid = data.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    return pid if _pid_is_alive(pid) else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ManifestError(Exception):
    """运行清单读写错误。``code`` 给调用方分支，不给人读。

    code 取值：``missing`` / ``corrupt`` / ``too_old`` / ``too_new``。
    """

    def __init__(self, code: str, message: str, *,
                 path: Optional[Path] = None, hint: str = "") -> None:
        self.code = code
        self.path = path
        self.hint = hint
        super().__init__(message)


class QuantityMismatch(ValueError):
    """选灯数量与 DIALux 实际落灯数量不一致。

    这不是「警告」：数量不一致时报告里的照度/LPD 都不属于这次方案，
    必须失败，不能出报告，更不能 delivered。
    """


class RunStatus(str, Enum):
    """运行的生命周期。与业务阶段正交，见 WorkflowStage。"""

    QUEUED = "queued"
    RUNNING = "running"
    #: 本轮已就绪、没有活动任务，等人决定下一步（停在 inputs_ready 之后的状态）。
    #: 不是终态：还能继续往前（选灯 → 真机 → 交付）。
    READY = "ready"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


#: 还在途中的状态——只有这两个会在重启时被认成 interrupted。
#: READY 故意不在这里：它是「做完了、等你」，重启后不该被标成中断。
IN_FLIGHT_STATUSES = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})
TERMINAL_STATUSES = frozenset({
    RunStatus.DONE, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.INTERRUPTED,
})


class WorkflowStage(str, Enum):
    """业务阶段。回答「走到哪一步」，不回答「成没成」。"""

    QUEUED = "queued"
    PARSED = "parsed"
    CONFIRMED = "confirmed"
    SELECTED = "selected"
    INPUTS_READY = "inputs_ready"
    REAL_RESULTS = "real_results"
    DELIVERED = "delivered"


#: 业务阶段只能向前。跳步允许（纯计算可以不走真机），回退只允许一种情况：
#: delivered 因 stale 撤回。撤回走 _withdraw_delivery，不走 advance。
STAGE_ORDER: tuple[WorkflowStage, ...] = (
    WorkflowStage.QUEUED,
    WorkflowStage.PARSED,
    WorkflowStage.CONFIRMED,
    WorkflowStage.SELECTED,
    WorkflowStage.INPUTS_READY,
    WorkflowStage.REAL_RESULTS,
    WorkflowStage.DELIVERED,
)
_STAGE_INDEX = {stage: index for index, stage in enumerate(STAGE_ORDER)}

#: 产物来源。预估与实算必须分开，报告与交付不能互相冒充。
ArtifactSource = Literal[
    "input", "estimated", "dialux_report", "dialux_project", "report", "delivery", "other",
]

#: stale 触发面：改什么，哪些来源的产物失效。
#: 旧产物保留但标 stale；delivered 一律撤（见 RunManifest.mark_stale）。
STALE_SCOPE: Dict[str, frozenset[str]] = {
    "input_changed": frozenset({"input", "estimated", "dialux_report", "dialux_project",
                                "report", "delivery"}),
    "confirmation_changed": frozenset({"estimated", "dialux_report", "dialux_project",
                                      "report", "delivery"}),
    "criteria_changed": frozenset({"estimated", "report", "delivery"}),
    "luminaire_changed": frozenset({"estimated", "dialux_report", "dialux_project",
                                   "report", "delivery"}),
}
STALE_REASONS = tuple(STALE_SCOPE)

#: 会连带把选灯快照标 stale 的触发面。判据改了不必然换灯，所以不在里面。
SELECTION_INVALIDATING = frozenset({
    "input_changed", "confirmation_changed", "luminaire_changed",
})


class ArtifactRef(BaseModel):
    """一个被登记过的产物。path 是绝对路径，只由服务端写入。"""

    key: str
    path: str
    bytes: int
    sha256: str
    source: ArtifactSource = "other"
    step: str = ""
    created_at: datetime = Field(default_factory=_now)
    #: 输入/确认/判据/灯具变更后，旧产物保留但标 stale，不删除。
    stale: bool = False
    stale_reason: Optional[str] = None


class Receipt(BaseModel):
    """外部动作的回执（真机 executor、交付、写盘……）。

    回执不是「成功日志」：ok=False 也要留，失败原因就是证据。
    """

    action: str
    ok: bool
    detail: str = ""
    raw: Dict[str, Any] = Field(default_factory=dict)
    at: datetime = Field(default_factory=_now)


class RunEvent(BaseModel):
    """阶段、状态或 stale 的一次变化。"""

    kind: Literal["stage", "status", "stale"]
    value: str
    note: str = ""
    at: datetime = Field(default_factory=_now)


class SelectionItem(BaseModel):
    """选中的一款灯及其数量。一款灯一行，混装就多行。"""

    count: int = Field(ge=1)
    sku: str = ""
    name: str = ""
    rated_power_w: Optional[float] = None
    cct_k: Optional[int] = None
    ra: Optional[float] = None
    ies_path: Optional[str] = None
    ies_sha256: Optional[str] = None


class SelectionPlacement(BaseModel):
    """外部给定的单个灯位。坐标单位米，rotation 为 STF 的 X/Y/Z 角度。"""

    x: float
    y: float
    z: Optional[float] = None
    rotation: List[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    sku: str = ""
    name: str = ""


class SelectionSnapshot(BaseModel):
    """选灯快照。后续 STF、落灯、报告都引这一组，不各自查库。

    ``layout_source`` 只允许两种值：
    - ``algorithm``：算法算出的【建议灯位】；
    - ``external``：外部给定的灯位，``placements`` 必须与 ``items`` 总盏数一致，
      坐标/旋转/型号原样进 STF，算法建议可被覆盖。
    """

    items: List[SelectionItem] = Field(default_factory=list)
    layout_source: Literal["algorithm", "external"] = "algorithm"
    placements: List[SelectionPlacement] = Field(default_factory=list)
    basis: str = ""
    created_at: datetime = Field(default_factory=_now)

    @property
    def total_count(self) -> int:
        return sum(item.count for item in self.items)

    def validate_layout(self) -> None:
        """校验 algorithm/external 两种来源的灯位契约。"""
        if self.layout_source == "external":
            if not self.placements:
                raise ValueError("外部给定灯位必须提供 placements：至少一个坐标")
            if len(self.placements) != self.total_count:
                raise ValueError(
                    f"给定灯位数量与选灯总盏数不一致："
                    f"placements={len(self.placements)}，items={self.total_count}")
            for i, p in enumerate(self.placements, start=1):
                if len(p.rotation) != 3:
                    raise ValueError(f"第 {i} 个灯位的 rotation 必须是 3 个数：{p.rotation}")
            # 叠点检测：30 个 DXF 圆实体可能只有 16 个唯一圆心。若直接按 30 个
            # 实体布灯，实际只走 16 个点，U0 会被输入本身拉低，不能再怪算法。
            duplicates = []
            for i in range(len(self.placements)):
                a = self.placements[i]
                for j in range(i + 1, len(self.placements)):
                    b = self.placements[j]
                    # 按平面坐标判叠点：z 缺省时不能把两颗同 xy 的灯当成不同位置；
                    # 照明平面里同一 xy 就是同一落点。
                    distance = math.hypot(a.x - b.x, a.y - b.y)
                    if distance < DUPLICATE_POSITION_TOLERANCE_M:
                        duplicates.append((i + 1, j + 1, distance, a, b))
            if duplicates:
                detail = "；".join(
                    f"第 {i} 与第 {j} 个 "
                    f"({a.x:.3f},{a.y:.3f},{0.0 if a.z is None else a.z:.3f})"
                    f"~({b.x:.3f},{b.y:.3f},{0.0 if b.z is None else b.z:.3f})"
                    f" 距离 {d:.3f} m"
                    for i, j, d, a, b in duplicates)
                raise ValueError(
                    f"给定灯位有 {len(duplicates)} 对重复坐标（阈值 "
                    f"{DUPLICATE_POSITION_TOLERANCE_M:.2f} m）：{detail}；"
                    "叠点会让实际灯数少于选灯数，U0 失真，请先去重或合并数量")
        elif self.placements:
            raise ValueError("layout_source=algorithm 时不应带 placements；"
                             "外部灯位请显式传 layout_source=external")

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json")


class RunManifest(BaseModel):
    """一次运行的全部身份、状态与证据。"""

    schema_version: int = SCHEMA_VERSION
    run_id: str
    project_id: str
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
    #: 真正开跑的时刻（wall time）。重启认账用它区分 pid 复用。
    started_at: Optional[float] = None
    #: 写入这份清单的进程。重启认账靠它区分「自己人」与「上次的人」。
    pid: Optional[int] = None

    #: 原始输入。形状由动作决定（DXF 路径 / TaskSpec），清单不解释业务含义。
    input: Dict[str, Any] = Field(default_factory=dict)
    input_fingerprint: str = ""
    #: 用户确认快照。改输入或改确认都要能被识别成「不是同一次运行」。
    confirmations: Dict[str, Any] = Field(default_factory=dict)
    confirmation_fingerprint: Optional[str] = None

    stage: WorkflowStage = WorkflowStage.QUEUED
    status: RunStatus = RunStatus.QUEUED

    #: 选灯快照与指纹。后续阶段只认这一组，不再回灯库查。
    selection: Optional[SelectionSnapshot] = None
    selection_fingerprint: Optional[str] = None
    selection_stale: bool = False

    #: 各阶段的摘要（解析概要、选中灯具、交付清单……）。只放小对象，
    #: 大块内容走 artifacts，避免清单变成第二个数据库。
    details: Dict[str, Any] = Field(default_factory=dict)
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    receipts: List[Receipt] = Field(default_factory=list)
    events: List[RunEvent] = Field(default_factory=list)
    stale_reasons: List[str] = Field(default_factory=list)

    error: Optional[str] = None
    cancel_requested: bool = False

    # ------------------------------------------------------------ 查询
    def artifact(self, key: str) -> Optional[ArtifactRef]:
        for ref in self.artifacts:
            if ref.key == key:
                return ref
        return None

    @property
    def artifact_keys(self) -> List[str]:
        return [ref.key for ref in self.artifacts]

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def has_source(self, source: str, *, include_stale: bool = False) -> bool:
        return any(
            ref.source == source and (include_stale or not ref.stale)
            for ref in self.artifacts)

    # ------------------------------------------------------------ 记录
    def _touch(self) -> None:
        self.updated_at = _now()

    def _event(self, kind: str, value: str, note: str = "") -> None:
        self.events.append(RunEvent(kind=kind, value=value, note=note))
        self._touch()

    def mark_running(self) -> None:
        if self.terminal:
            raise ValueError(f"运行 {self.run_id} 已是终态 {self.status.value}，不能再开跑")
        if self.started_at is None:
            self.started_at = time.time()
        if self.status is RunStatus.QUEUED:
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value)

    def begin_activity(self, action: str = "", job_id: str = "") -> None:
        """一个动作为始：标回 RUNNING，并留一个在途标记。

        为什么要留标记：RUNNING → READY 是由动作**自己收尾**时写的。
        进程要是死在动作中间，就没人来收尾——重启后只看状态会把它当成「就绪」，
        而事实上半个动作没收尾（2026-12-03 的坑，12-04 补）。
        """
        if self.terminal:
            return
        if self.status in (RunStatus.QUEUED, RunStatus.READY):
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value,
                        f"开始动作：{action or '未命名'}")
        if self.started_at is None:
            self.started_at = time.time()
        self.details["activity"] = {
            "action": action, "job_id": job_id,
            "started_at": _now().isoformat(),
        }
        self._touch()

    def end_activity(self, note: str = "") -> None:
        """动作收尾（成功失败都算）：清在途标记；没在跑就回 READY。"""
        if self.terminal:
            return
        self.details.pop("activity", None)
        if self.status is RunStatus.RUNNING:
            self.status = RunStatus.READY
            self._event("status", RunStatus.READY.value, note or "动作收尾，等待下一步")
        self._touch()

    def advance(self, stage: WorkflowStage, note: str = "") -> None:
        """向前推进业务阶段。跳步允许，回退与重复不允许。"""
        if self.terminal:
            raise ValueError(f"运行 {self.run_id} 已是终态 {self.status.value}，不能推进阶段")
        if _STAGE_INDEX[stage] <= _STAGE_INDEX[self.stage]:
            raise ValueError(
                f"阶段只能向前：当前 {self.stage.value}，目标 {stage.value}")
        # stale 的选灯快照不能继续生成实算输入：否则过期方案会被拿去配新实测，
        # 最后以 delivered 的形态混进交付。
        if stage is WorkflowStage.INPUTS_READY and self.selection_stale:
            raise ValueError(
                "选灯快照已 stale（输入/确认/灯具变更后未重选），"
                "不能推进到 inputs_ready；请重新选灯或开新运行")
        if stage is WorkflowStage.DELIVERED:
            self._require_real_evidence()
            # 同源检查放在 advance 里，而不是只放 deliver()：壳可以不经 deliver()
            # 直接推进阶段（`record_action(stage="delivered")`），
            # 只守 deliver() 等于给这条路留了个后门。
            self._require_evo_pairs_with_report()
        if self.status is RunStatus.QUEUED:
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value)
        self.stage = stage
        self._event("stage", stage.value, note)
        if stage is WorkflowStage.DELIVERED:
            self.status = RunStatus.DONE
            self._event("status", RunStatus.DONE.value, "已交付")
        elif stage is WorkflowStage.INPUTS_READY:
            # 「本轮做完了、没在跑、等你下一步」——流水线这一段到此为止，
            # 后面要么进真机、要么等人决定。以前没有这个词，只能一直叫 running，
            # 界面就一直显示「运行中 · 65%」，5 分钟 10 分钟都不变。
            self.status = RunStatus.READY
            self._event("status", RunStatus.READY.value, "本轮已就绪，无活动任务")
        elif self.status is RunStatus.READY:
            # 从 READY 继续往前（比如开始算读数）：又有活动任务了。
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value, "继续下一步")

    def add_artifact(self, key: str, path: str | Path, *,
                     source: ArtifactSource = "other", step: str = "",
                     replace: bool = False) -> ArtifactRef:
        """登记产物。默认不允许同 key 换文件，避免「同名不同物」。"""
        target = Path(path)
        if not target.is_file():
            raise FileNotFoundError(f"产物文件不存在：{target}")
        digest = sha256_file(target)
        size = target.stat().st_size
        existing = self.artifact(key)
        if existing is not None:
            if not replace and existing.path == str(target.resolve()) \
                    and existing.sha256 == digest:
                return existing
            if not replace:
                raise ValueError(
                    f"产物 key {key!r} 已登记（{existing.path}），"
                    f"要换文件请显式 replace=True")
            self.artifacts = [ref for ref in self.artifacts if ref.key != key]
        ref = ArtifactRef(
            key=key, path=str(target.resolve()), bytes=size, sha256=digest,
            source=source, step=step,
        )
        self.artifacts.append(ref)
        self._touch()
        return ref

    def record_receipt(self, action: str, ok: bool, detail: str = "",
                       raw: Optional[Dict[str, Any]] = None) -> Receipt:
        receipt = Receipt(action=action, ok=ok, detail=detail, raw=dict(raw or {}))
        self.receipts.append(receipt)
        self._touch()
        return receipt

    # ------------------------------------------------------------ 选灯
    def select(self, selection: SelectionSnapshot, *, basis: str = "") -> SelectionSnapshot:
        """记录选灯快照。只允许在 confirmed 之后、selected 之前/同一次幂等重放。"""
        if self.terminal:
            raise ValueError(f"运行 {self.run_id} 已是终态 {self.status.value}，不能选灯")
        if not selection.items:
            raise ValueError("选灯快照不能为空：至少一款灯")
        if basis:
            selection.basis = basis
        fingerprint = fingerprint_of(
            selection.model_dump(mode="json"), namespace="selection")
        if self.stage is WorkflowStage.SELECTED:
            if fingerprint == self.selection_fingerprint:
                return self.selection or selection
            raise ValueError(
                f"运行 {self.run_id} 已选过灯；要换灯请开新运行，"
                f"否则下游产物会与选灯快照对不上")
        if self.stage is not WorkflowStage.CONFIRMED:
            raise ValueError(
                f"选灯前先确认解析结果（当前 {self.stage.value}）")
        self.selection = selection
        self.selection_fingerprint = fingerprint
        self.selection_stale = False
        self.advance(WorkflowStage.SELECTED, "选灯快照已确认")
        self.record_receipt(
            "select", True, detail=f"{selection.total_count} 件",
            raw={"selection_fingerprint": fingerprint})
        return selection

    # ------------------------------------------------------------ 实算与交付
    def _require_real_evidence(self) -> None:
        if self.selection_stale:
            raise ValueError(
                "选灯快照已 stale（输入/确认/灯具变更后未重选），"
                "不能记录实算结果或交付；请重新选灯或开新运行")
        if not self.has_source("dialux_report"):
            raise ValueError(
                "delivered 只能由 dialux_report 触发：没有非 stale 的 DIALux 实算产物")

    def _artifacts_by_source(self, source: str) -> List[ArtifactRef]:
        """按**来源**找产物，不认 key。

        key 是「这东西在这份包里叫什么」，source 是「它从哪来」。同一件事在不同壳里
        叫过 `dialux_report` 和 `dialux_report_pdf`——按 key 找的结果不是报错，
        而是**配对校验永远找不到、静默放过**（2026-12-03 展示层核出来的）。
        """
        return [r for r in self.artifacts if r.source == source]

    def _require_evo_pairs_with_report(self) -> None:
        """最终 .evo 与实算 PDF 必须同属一次运行。

        只登记了 PDF 而没登记 .evo 不算错（有些流程只回读报表），
        但**两个都在**时必须都非 stale——否则就是把「旧工程的坐标」
        配上「新报表的数字」，报告里每个数都对不上那张图。

        按 source 找而不是按 key：key 是壳起的名字，会漂；
        `dialux_report` / `dialux_project` 才是这两个产物的来源口径。
        """
        reports = self._artifacts_by_source("dialux_report")
        projects = self._artifacts_by_source("dialux_project")
        if not reports or not projects:
            return
        stale = [r.key for r in (*reports, *projects) if r.stale]
        if stale:
            raise ValueError(
                f"最终工程与实算报表不同源：{stale} 已 stale，不能一起交付")

    def record_real_results(self, *, actual_count: int,
                            metrics: Optional[Dict[str, Any]] = None,
                            report_path: str | Path | None = None,
                            evo_path: str | Path | None = None,
                            note: str = "") -> Optional[ArtifactRef]:
        """记录 DIALux 实算结果。数量与选灯快照不一致时必须失败。

        ``evo_path`` 是这次运行的**最终**工程（所有灯具/家具/计算改完之后另存的那份）。
        它和 ``report_path`` 一起登记，才能证明「报告里的数字来自这张图」。

        失败时只留 receipt 与事件，不登记 report/delivery 产物，也不推进到
        real_results 之后的任何阶段。这样报告与交付在结构上就拿不到「假的实测」。
        """
        if self.selection is None:
            raise ValueError("没有选灯快照，不能记录实算结果")
        if self.selection_stale:
            raise ValueError(
                "选灯快照已 stale（输入/确认/灯具变更后未重选），"
                "不能记录实算结果；请重新选灯或开新运行")
        selected = self.selection.total_count
        actual = int(actual_count)
        if actual != selected:
            message = (
                f"选灯 {selected} 件，DIALux 实际落 {actual} 件；"
                f"数量不一致，不能出报告/交付")
            self.record_receipt(
                "real_results", False, message,
                raw={"selected_count": selected, "actual_count": actual})
            self.fail(message)
            raise QuantityMismatch(message)

        ref: Optional[ArtifactRef] = None
        if report_path is not None:
            ref = self.add_artifact(
                "dialux_report", report_path, source="dialux_report",
                step="real_results")
        if evo_path is not None:
            self.add_artifact(
                "dialux_evo", evo_path, source="dialux_project",
                step="real_results")
        self.details["real_results"] = {
            "actual_count": actual,
            "metrics": dict(metrics or {}),
            "note": note,
            "evo_recorded": evo_path is not None,
        }
        if _STAGE_INDEX[self.stage] < _STAGE_INDEX[WorkflowStage.REAL_RESULTS]:
            self.advance(WorkflowStage.REAL_RESULTS, "DIALux 实算结果回读")
        self.record_receipt(
            "real_results", True, detail=f"{actual} 件",
            raw={"selected_count": selected, "actual_count": actual})
        return ref

    def deliver(self, note: str = "") -> None:
        """交付。前置是 non-stale 的 dialux_report；预测/预估不能触发。"""
        if self.stage is WorkflowStage.DELIVERED:
            return
        self._require_real_evidence()
        self._require_evo_pairs_with_report()
        if _STAGE_INDEX[self.stage] < _STAGE_INDEX[WorkflowStage.REAL_RESULTS]:
            raise ValueError("还没有实算结果，不能交付")
        self.advance(WorkflowStage.DELIVERED, note or "交付")
        self.record_receipt("deliver", True, note)

    # ------------------------------------------------------------ stale
    def mark_stale(self, reason: str) -> List[str]:
        """按触发面把对应来源的产物标 stale。旧产物保留，不删除。

        delivered 一律撤回：交付包里已经有数，输入/确认/判据/灯具一变，
        它就不再是这次方案的交付物。
        """
        if reason not in STALE_SCOPE:
            raise ValueError(
                f"未知 stale 原因 {reason!r}；可用：{', '.join(STALE_REASONS)}")
        sources: Set[str] = set(STALE_SCOPE[reason])
        touched: List[str] = []
        for ref in self.artifacts:
            if ref.source in sources and not ref.stale:
                ref.stale = True
                ref.stale_reason = reason
                touched.append(ref.key)
        if reason not in self.stale_reasons:
            self.stale_reasons.append(reason)
        if reason in SELECTION_INVALIDATING:
            self.selection_stale = True
        if self.stage is WorkflowStage.DELIVERED:
            self._withdraw_delivery(reason)
        self._event("stale", reason, f"{len(touched)} 个产物标记 stale")
        self._touch()
        return touched

    def _withdraw_delivery(self, reason: str) -> None:
        """delivered 撤回：阶段退回 real_results，状态回到 running。"""
        if self.stage is not WorkflowStage.DELIVERED:
            return
        self.stage = WorkflowStage.REAL_RESULTS
        self.status = RunStatus.RUNNING
        self._event("status", RunStatus.RUNNING.value, f"delivered 已撤回：{reason}")

    # ------------------------------------------------------------ 终态
    def fail(self, error: str) -> None:
        if self.terminal:
            return
        self.status = RunStatus.FAILED
        self.error = error
        self._event("status", RunStatus.FAILED.value, error)

    def cancel(self, reason: str = "") -> None:
        if self.terminal:
            return
        self.cancel_requested = True
        self.status = RunStatus.CANCELLED
        self.error = reason or None
        self._event("status", RunStatus.CANCELLED.value, reason)

    def interrupt(self, reason: str = "") -> None:
        if self.terminal:
            return
        self.status = RunStatus.INTERRUPTED
        self.error = reason or None
        self._event("status", RunStatus.INTERRUPTED.value, reason)

    def reopen_for_resume(
        self,
        reason: str = "",
        *,
        pid: Optional[int] = None,
        started_at: Optional[float] = None,
        allow_failed: bool = False,
    ) -> int:
        """从 interrupted / ready（或显式 allow_failed 时的 failed）显式重开用于 A2 断点续跑。"""
        allowed = {RunStatus.INTERRUPTED, RunStatus.READY}
        if allow_failed:
            allowed.add(RunStatus.FAILED)
        if self.status not in allowed:
            raise ValueError(
                f"运行 {self.run_id} 当前状态为 {self.status.value}，不允许断点续跑"
            )
        resume_count = int(self.details.get("resume_count") or 0) + 1
        note = reason.strip() or f"第 {resume_count} 次断点续跑"
        self.status = RunStatus.READY
        self.error = None
        self.details.pop("activity", None)
        self.pid = pid if pid is not None else os.getpid()
        self.started_at = started_at if started_at is not None else time.time()
        self.details["resume_count"] = resume_count
        self._event("status", RunStatus.READY.value, note)
        self.record_receipt("resume", True, detail=note)
        self._touch()
        return resume_count

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json")


def fingerprint_of(value: Any, *, namespace: str = "input") -> str:
    """稳定指纹：键排序、无空格、UTF-8。

    同一份输入在不同进程、不同机器上必须得到同一个值；否则「输入变没变」
    这个问题永远答不准。
    """
    doc = {namespace: value}
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return sha256_bytes(raw)


def _safe_run_id(run_id: str) -> str:
    safe = (run_id or "").strip()
    if not safe or any(c in safe for c in ("/", "\\", ":", "..")):
        raise ValueError(f"run_id 不合法：{run_id!r}")
    return safe


class ManifestStore:
    """一个业务根一个清单仓。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root) / RUNS_DIR

    # ------------------------------------------------------------ 路径
    def run_dir(self, run_id: str) -> Path:
        return self.root / _safe_run_id(run_id)

    def path_of(self, run_id: str) -> Path:
        return self.run_dir(run_id) / MANIFEST_NAME

    def artifact_dir(self, run_id: str) -> Path:
        return self.run_dir(run_id) / ARTIFACTS_DIR

    # ------------------------------------------------------------ 写
    def save(self, manifest: RunManifest) -> Path:
        manifest.updated_at = _now()
        payload = manifest.model_dump(mode="json")
        path = self.path_of(manifest.run_id)
        atomic_write_bytes(
            path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        return path

    def write_artifact(self, run_id: str, key: str, data: bytes, *,
                       suffix: str = ".json") -> Path:
        """把产物写到该运行的 artifacts/ 下。key 只允许文件名安全字符。"""
        safe = _safe_run_id(key)
        if "." in safe:
            raise ValueError(f"产物 key 不能带扩展名：{key!r}")
        path = self.artifact_dir(run_id) / f"{safe}{suffix}"
        atomic_write_bytes(path, data)
        return path

    # ------------------------------------------------------------ 读
    def load(self, run_id: str) -> RunManifest:
        path = self.path_of(run_id)
        if not path.is_file():
            raise ManifestError("missing", f"运行清单不存在：{path}", path=path,
                                hint="run_id 可能打错，或这次运行从未落盘。")
        # Windows 上 os.replace 与并发读会短时撞锁：读也重试几次，
        # 否则界面轮询正好撞上写盘就会看到「清单读不出来」这种假故障。
        text: Optional[str] = None
        last: OSError | None = None
        for attempt in range(5):
            try:
                text = path.read_text(encoding="utf-8")
                break
            except PermissionError as exc:
                last = exc
                time.sleep(0.02 * (attempt + 1))
            except OSError as exc:
                last = exc
                break
        if text is None:
            raise ManifestError(
                "corrupt",
                f"运行清单读不出来：{type(last).__name__}: {last}",
                path=path) from None
        try:
            doc = json.loads(text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ManifestError(
                "corrupt", f"运行清单读不出来：{type(exc).__name__}: {exc}",
                path=path) from None
        if not isinstance(doc, dict):
            raise ManifestError("corrupt", f"运行清单顶层不是对象：{path}", path=path)
        version = doc.get("schema_version")
        if not isinstance(version, int):
            raise ManifestError(
                "corrupt", f"运行清单缺 schema_version：{path}", path=path,
                hint="缺版本号就无法判断该不该读，按坏文件处理。")
        if version != SCHEMA_VERSION:
            code = "too_old" if version < SCHEMA_VERSION else "too_new"
            raise ManifestError(
                code,
                f"运行清单版本不符（文件 {version}，应用 {SCHEMA_VERSION}）：{path}",
                path=path,
                hint="不静默升级：用能读它的版本打开，或重跑一次生成新清单。")
        try:
            return RunManifest.model_validate(doc)
        except Exception as exc:  # noqa: BLE001 - 统一翻成清单错误
            raise ManifestError(
                "corrupt", f"运行清单校验失败：{type(exc).__name__}: {exc}",
                path=path) from None

    def ids(self) -> List[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.parent.name for p in self.root.glob(f"*/{MANIFEST_NAME}"))

    def list(self, project_id: Optional[str] = None) -> List[RunManifest]:
        out: List[RunManifest] = []
        for run_id in self.ids():
            try:
                manifest = self.load(run_id)
            except ManifestError:
                continue
            if project_id is None or manifest.project_id == project_id:
                out.append(manifest)
        out.sort(key=lambda m: m.updated_at, reverse=True)
        return out

    # ------------------------------------------------------------ 重启认账
    def reap_interrupted(self, *, pid: Optional[int] = None,
                         process_started_at: Optional[float] = None) -> List[str]:
        """把上一个进程留下的在途运行标成 interrupted，返回被标的 run_id。

        跳过时不能只看 pid：Windows 会复用 pid。若记录的 ``started_at`` 早于
        本进程启动时刻，即使 pid 相同也说明是上一辈子的事，照样认成 interrupted。
        拿不到进程启动时刻时退回只看 pid（已知边界）。
        """
        me = pid if pid is not None else os.getpid()
        holder = _active_server_lock_pid(self.root)
        if holder is not None and holder != me:
            return []
        process_start = (process_started_at if process_started_at is not None
                         else current_process_started_at())
        touched: List[str] = []
        for manifest in self.list():
            # READY 却还留着在途标记 = 收尾没写完（或动作没回来）。
            # 正常路径不会出现：begin_activity 把状态标成 RUNNING，死在动作中间
            # 会走上面那条「在途」分支；这里守的是半截写入与旧数据。
            stuck = manifest.status is RunStatus.READY and bool(
                (manifest.details or {}).get("activity"))
            if manifest.status not in IN_FLIGHT_STATUSES and not stuck:
                continue
            started = (manifest.started_at if manifest.started_at is not None
                       else manifest.created_at.timestamp())
            same_process = manifest.pid == me
            if same_process and process_start is not None and started < process_start - 1.0:
                same_process = False
            if same_process:
                continue
            if stuck:
                activity = (manifest.details or {}).get("activity") or {}
                reason = (f"上一次动作「{activity.get('action') or '未知'}」没有收尾"
                          "（进程已退出），这不是最终结果")
            else:
                reason = (
                    "pid 复用：记录开始时间早于当前进程启动，按上一次运行中断处理"
                    if manifest.pid == me else
                    "上一次运行中断（进程已退出），这不是最终结果")
            manifest.interrupt(reason)
            try:
                self.save(manifest)
            except OSError:
                continue
            touched.append(manifest.run_id)
        return touched


__all__ = [
    "ARTIFACTS_DIR",
    "ArtifactRef",
    "ArtifactSource",
    "IN_FLIGHT_STATUSES",
    "MANIFEST_NAME",
    "ManifestError",
    "ManifestStore",
    "QuantityMismatch",
    "Receipt",
    "RUNS_DIR",
    "SERVER_LOCK_NAME",
    "RunEvent",
    "RunManifest",
    "RunStatus",
    "SCHEMA_VERSION",
    "SELECTION_INVALIDATING",
    "STAGE_ORDER",
    "STALE_REASONS",
    "STALE_SCOPE",
    "SelectionItem",
    "SelectionPlacement",
    "SelectionSnapshot",
    "TERMINAL_STATUSES",
    "WorkflowStage",
    "fingerprint_of",
]
