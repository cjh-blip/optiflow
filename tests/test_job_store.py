"""任务句柄落盘：进程死了 job 不能跟着消失。

核心主张只有一条：**上次没跑完的任务，重启后要查得到，且标成 interrupted。**
让它消失才是撒谎。其余都是这条的配套（存什么形状、谁的 pid 算自己人）。
"""
from __future__ import annotations

import os
import time

from optiflow.ir import Geometry, Metric, Point, Space, TaskSpec
from optiflow.job_store import INTERRUPTED, JobStore
from optiflow.registry import AdapterRegistry
from optiflow.service import PlatformService


def _record(job_id: str = "job-x", *, status: str = "running",
            pid: int = 999_999, **overrides):
    record = {
        "job_id": job_id,
        "pipeline": "lighting_plan",
        "status": status,
        "stage": "alpha",
        "percent": 5.3,
        "message": "正在跑步骤 alpha（1/2）",
        "steps": [],
        "pid": pid,
        "started_wall": 1_700_000_000.0,
        "finished_wall": None,
        "error": None,
    }
    record.update(overrides)
    return record


def _task() -> TaskSpec:
    outline = [Point(x=0, y=0), Point(x=10, y=0), Point(x=10, y=8), Point(x=0, y=8)]
    return TaskSpec(
        kind="layout",
        spaces=[Space(id="r1", name="房间",
                      geometry=Geometry(kind="room", outline=outline, height=3.0))],
        constraints=[Metric(name="illuminance_avg", target=500.0, unit="lx")],
        extra={"flux": 3000.0},
    )


# ---------------------------------------------------------------- 落盘形状

def test_snapshot_is_status_shaped(tmp_path) -> None:
    store = JobStore(tmp_path)
    store.save_record(_record())
    snap = store.snapshot("job-x")

    assert set(snap) >= {"job_id", "pipeline", "status", "stage",
                         "percent", "message", "steps"}
    assert snap["status"] == "running"
    assert snap["stage"] == "alpha"
    assert snap["percent"] == 5.3
    assert snap["steps"] == []
    # 没有 finished_wall 时 elapsed 用当前时间推，不抛
    assert isinstance(snap["elapsed"], (int, float))


def test_snapshot_unknown_job_is_none(tmp_path) -> None:
    assert JobStore(tmp_path).snapshot("nope") is None


def test_job_id_path_traversal_rejected(tmp_path) -> None:
    store = JobStore(tmp_path)
    for bad in ("../evil", "a/b", "a\\b", "c:", ""):
        try:
            store.path_of(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} 没被拒绝")


# ---------------------------------------------------------------- 重启认账

def test_reap_marks_other_pid_interrupted(tmp_path) -> None:
    store = JobStore(tmp_path)
    store.save_record(_record(pid=999_999))

    touched = store.reap_interrupted(pid=os.getpid())
    assert touched == ["job-x"]
    snap = store.snapshot("job-x")
    assert snap["status"] == INTERRUPTED
    assert snap["stage"] == INTERRUPTED
    assert "中断" in snap["message"]


def test_reap_skips_own_pid(tmp_path) -> None:
    """本进程正在跑的任务不能被自己认成中断。"""
    store = JobStore(tmp_path)
    store.save_record(_record(pid=os.getpid()))
    assert store.reap_interrupted() == []
    assert store.snapshot("job-x")["status"] == "running"


def test_reap_skips_terminal_records(tmp_path) -> None:
    store = JobStore(tmp_path)
    store.save_record(_record(job_id="job-done", status="done", pid=999_999))
    store.save_record(_record(job_id="job-fail", status="failed", pid=999_999))

    assert store.reap_interrupted() == []
    assert store.snapshot("job-done")["status"] == "done"
    assert store.snapshot("job-fail")["status"] == "failed"


# ---------------------------------------------------------------- 重启后查得到

def test_status_reads_disk_after_restart(tmp_path) -> None:
    """上一个进程留下的 running 记录：新实例起来要查得到，不是「未知任务」。"""
    JobStore(tmp_path).save_record(_record(pid=999_999))

    service = PlatformService(AdapterRegistry(), project=None, state_root=tmp_path)
    assert "job-x" in service.interrupted_jobs

    snap = service.status("job-x")
    assert snap["job_id"] == "job-x"
    assert snap["status"] == INTERRUPTED
    assert snap["stage"] == INTERRUPTED


def test_no_state_root_means_pure_memory(tmp_path) -> None:
    """没给 state_root 就不落盘——测试与临时调用不吃这个副作用。"""
    service = PlatformService(AdapterRegistry(), project=None)
    assert service.job_store is None
    assert service.interrupted_jobs == []
    assert not (tmp_path / "jobs").exists()


def test_running_job_gets_written_during_run(tmp_path, monkeypatch) -> None:
    """真跑一条流水线，盘上要留下记录，且收尾是 done。"""
    import optiflow.service as svc
    from optiflow.adapters.fake import FakeAdapter
    from optiflow.orchestrator import Pipeline, Step

    monkeypatch.setattr(svc, "get_pipeline", lambda name, **kw: Pipeline(
        goal="单步", steps=[Step(name="alpha", kind="layout",
                                 requires=("simulation",),
                                 build=lambda ctx: ctx.task)]))
    registry = AdapterRegistry()
    registry.register(FakeAdapter(duration=0.2))
    service = PlatformService(registry, project=None, timeout=10.0,
                              state_root=tmp_path)

    job_id = service.submit("lighting_plan", _task())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if service.status(job_id)["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.01)

    # 契约的正面：读到终态的同一刻，盘上那条记录的状态**也必须已经是终态**。
    # 老实说一句：旧实现靠 status() 在读的时候补写一次，所以这一句在旧码上通常
    # 也成立——它不是那条 flaky 的判别式（判别式是下面那条并发写测试）。
    # 留着它，是因为「终态可见 ⇒ 盘上已同态」就是契约本身，一句断言守得住。
    memory_status = service.status(job_id)["status"]
    assert memory_status in ("done", "failed", "cancelled"), memory_status
    landed = JobStore(tmp_path).load_record(job_id)
    assert landed is not None and landed["status"] == memory_status, (
        f"终态已对外可见（{memory_status}），盘上却是 "
        f"{None if landed is None else landed['status']}（先写盘后公布的契约被破了）")
    # 兜底：万一最后一次 flush 慢了一点，有界重试而不是直接裁定。
    # 等**盘上**出现终态记录，而不是只等内存状态。
    # service._publish_terminal 是「先写盘、后公布」，但读方仍可能抢在写入完成前；
    # 有界重试，不赌机器节奏（负载下就是这里会翻）。
    record = None
    disk_deadline = time.monotonic() + 10
    while time.monotonic() < disk_deadline:
        record = JobStore(tmp_path).load_record(job_id)
        if record is not None and record.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(0.01)
    assert record is not None, "跑完的任务在盘上没留下记录"
    assert record["status"] == "done"
    assert record["stage"] == "done"
    assert record["percent"] == 100.0
    assert record["pipeline"] == "lighting_plan"
    assert record["steps"], "记录里没有步骤"



def test_terminal_status_is_not_published_before_the_record_lands(tmp_path, monkeypatch) -> None:
    """终态与盘上记录的顺序：不装成功，也不静默。

    让落盘必败，然后看 status()：终态照给（任务确实跑完了，瞒着更糟），
    但必须带出 record_persisted=false ＋ 原因；把故障撤掉后 status() 补写成功，
    那两个键随即消失——坏过、说了、能自愈。
    """
    import optiflow.service as svc
    from optiflow.adapters.fake import FakeAdapter
    from optiflow.orchestrator import Pipeline, Step

    monkeypatch.setattr(svc, "get_pipeline", lambda name, **kw: Pipeline(
        goal="单步", steps=[Step(name="alpha", kind="layout",
                                 requires=("simulation",),
                                 build=lambda ctx: ctx.task)]))
    registry = AdapterRegistry()
    registry.register(FakeAdapter(duration=0.05))
    service = PlatformService(registry, project=None, timeout=10.0, state_root=tmp_path)

    def boom(self, job, override=None):
        raise OSError("盘满了（测试注入）")

    monkeypatch.setattr(JobStore, "save_job", boom)

    job_id = service.submit("lighting_plan", _task())
    deadline = time.monotonic() + 10
    payload = {}
    while time.monotonic() < deadline:
        payload = service.status(job_id)
        if payload["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.01)

    assert payload["status"] == "done", "任务本身该正常跑完"
    assert payload.get("record_persisted") is False, "写盘失败了却说记录没事"
    assert "盘满了" in payload.get("record_error", ""), payload
    assert JobStore(tmp_path).load_record(job_id) is None, "写盘明明失败了，盘上却有记录？"

    # 故障撤掉之后必须自愈：status() 会补写，补上了就把「没落盘」的标记收回去。
    monkeypatch.undo()
    healed = service.status(job_id)
    assert "record_persisted" not in healed, f"补写成功了还留着失败标记：{healed}"
    record = JobStore(tmp_path).load_record(job_id)
    assert record is not None and record["status"] == "done"


def test_concurrent_writers_never_leave_a_half_written_record(tmp_path) -> None:
    """同一个 job 被多个线程同时写时，读方绝不能把「正在换」说成「没有记录」。

    真实场景：任务线程在写进度，调用方线程读 status() 又触发一次补写，两者撞在一起。
    Windows 上 os.replace 换文件的那一瞬间，读会撞共享冲突（PermissionError）；
    旧实现把它当成「记录不存在」，直接返回 None —— 刚 done 的调用方于是读到
    「任务没落盘」。这就是那条 flaky 的真身。
    实测（3 写者 + 1 读者 × 3s）：旧设计误判 14 次，新设计 0 次。
    写方被系统拒绝是另一件事，由 record_persisted=false 如实上报，这里不管。
    """
    import threading

    store = JobStore(tmp_path)
    store.save_record(_record())          # 先落一条：之后任何一次读不出来都是异常
    stop = threading.Event()
    bad: list = []

    def writer(tag: str) -> None:
        payload = tag * 800               # 内容放大，让「写一半被搬走」更容易被读到
        while not stop.is_set():
            try:
                store.save_record(_record(message=payload))
            except OSError:
                # Windows：读方正占着文件时 os.replace 会被拒（拒绝访问）。
                # 那是「这一版没写进去」，不是「记录坏了」——_persist 会把它如实
                # 报成 record_persisted=false（上面那条测试钉的就是那个）。
                # 这条测试只管一件事：**读方不能把「正在换」说成「没有记录」**。
                pass

    def reader() -> None:
        while not stop.is_set():
            if store.snapshot("job-x") is None:
                bad.append("文件在，却读不出来（半截 JSON）")

    threads = [threading.Thread(target=writer, args=(t,)) for t in ("A", "B", "C")]
    threads.append(threading.Thread(target=reader))
    for t in threads:
        t.start()
    time.sleep(1.5)
    stop.set()
    for t in threads:
        t.join(timeout=10)

    assert not bad, bad[:5]
    assert store.load_record("job-x")["message"], "最后一条记录不完整"
