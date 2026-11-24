"""运行清单：一次工作流运行是什么、走到哪、产出了什么、凭什么可信。

为什么不能只靠 JobStore：

- JobStore 存的是「任务快照」，回答 status 够用；它回答不了「这次运行用了哪份输入、
  谁确认了什么、产物哈希是多少、这个数是预测还是实测」。
- JobStore 的字段是有限集合，往里加运行语义会把「通用任务」和「照明工作流」
  搅成一层。RunManifest 是运行的身份与证据链，JobStore 继续只做任务快照。

一次运行一个目录：``<业务根>/runs/<run_id>/manifest.json``，产物放同目录的
``artifacts/`` 下。清单里每个产物都记 ``path + bytes + sha256 + source``，
下载按 key 走白名单，不接受调用方给路径。

版本纪律与 project_store 一致：读到不认识的 schema_version 一律报错，
不猜、不静默升级。旧记录能读就读，读不懂就说清楚。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from .fsutil import atomic_write_bytes, sha256_bytes, sha256_file

#: 清单格式版本。字段含义变化时 +1。
SCHEMA_VERSION = 1

#: 业务根下的运行目录名。
RUNS_DIR = "runs"

#: 每个运行目录里的清单文件名。
MANIFEST_NAME = "manifest.json"

#: 产物子目录名。
ARTIFACTS_DIR = "artifacts"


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


class RunStatus(str, Enum):
    """运行的生命周期。与业务阶段正交，见 WorkflowStage。"""

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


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


#: 业务阶段只能向前。跳步允许（纯计算可以不走真机），回退不允许。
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

#: 产物来源。预测与实测必须分开，报告里不能混用。
ArtifactSource = Literal["input", "prediction", "real", "report", "delivery", "other"]


class ArtifactRef(BaseModel):
    """一个被登记过的产物。path 是绝对路径，只由服务端写入。"""

    key: str
    path: str
    bytes: int
    sha256: str
    source: ArtifactSource = "other"
    step: str = ""
    created_at: datetime = Field(default_factory=_now)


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
    """阶段或状态的一次变化。用统一形状，界面不用记两套时间线。"""

    kind: Literal["stage", "status"]
    value: str
    note: str = ""
    at: datetime = Field(default_factory=_now)


class RunManifest(BaseModel):
    """一次运行的全部身份、状态与证据。"""

    schema_version: int = SCHEMA_VERSION
    run_id: str
    project_id: str
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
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

    #: 各阶段的摘要（解析概要、选中灯具、交付清单……）。只放小对象，
    #: 大块内容走 artifacts，避免清单变成第二个数据库。
    details: Dict[str, Any] = Field(default_factory=dict)
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    receipts: List[Receipt] = Field(default_factory=list)
    events: List[RunEvent] = Field(default_factory=list)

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

    # ------------------------------------------------------------ 记录
    def _touch(self) -> None:
        self.updated_at = _now()

    def _event(self, kind: str, value: str, note: str = "") -> None:
        self.events.append(RunEvent(kind=kind, value=value, note=note))
        self._touch()

    def mark_running(self) -> None:
        if self.terminal:
            raise ValueError(f"运行 {self.run_id} 已是终态 {self.status.value}，不能再开跑")
        if self.status is RunStatus.QUEUED:
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value)

    def advance(self, stage: WorkflowStage, note: str = "") -> None:
        """向前推进业务阶段。跳步允许，回退与重复不允许。"""
        if self.terminal:
            raise ValueError(f"运行 {self.run_id} 已是终态 {self.status.value}，不能推进阶段")
        if _STAGE_INDEX[stage] <= _STAGE_INDEX[self.stage]:
            raise ValueError(
                f"阶段只能向前：当前 {self.stage.value}，目标 {stage.value}")
        if self.status is RunStatus.QUEUED:
            self.status = RunStatus.RUNNING
            self._event("status", RunStatus.RUNNING.value)
        self.stage = stage
        self._event("stage", stage.value, note)
        if stage is WorkflowStage.DELIVERED:
            self.status = RunStatus.DONE
            self._event("status", RunStatus.DONE.value, "已交付")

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
    def reap_interrupted(self, *, pid: Optional[int] = None) -> List[str]:
        """把上一个进程留下的在途运行标成 interrupted，返回被标的 run_id。

        跳过 pid 相同的记录：那是本进程自己起的运行，还在跑。
        """
        me = pid if pid is not None else os.getpid()
        touched: List[str] = []
        for manifest in self.list():
            if manifest.status not in IN_FLIGHT_STATUSES:
                continue
            if manifest.pid == me:
                continue
            manifest.interrupt("上一次运行中断（进程已退出），这不是最终结果")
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
    "Receipt",
    "RUNS_DIR",
    "RunEvent",
    "RunManifest",
    "RunStatus",
    "SCHEMA_VERSION",
    "STAGE_ORDER",
    "TERMINAL_STATUSES",
    "WorkflowStage",
    "fingerprint_of",
]
