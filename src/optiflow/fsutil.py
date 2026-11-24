"""小文件工具：原子写与哈希。

为什么单独一层：job_store / project_store / run_manifest 都要「先写临时文件再替换」。
三处各抄一遍，Windows 上的重试策略会慢慢漂开。这里只放最基础的两件事，
任务、项目、运行这些业务含义不进来。

原子写的关键不在「写失败」，而在**写到一半时进程被杀**：目标文件变成半截，
下一次打开直接失败，而原本那份好文件已经没了。先写 .tmp 再 os.replace，
要么旧文件完整，要么新文件完整。
"""
from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path
from typing import Optional


def atomic_write_bytes(path: str | Path, data: bytes, *, retries: int = 5) -> Path:
    """先写 .tmp 再替换。Windows 上 os.replace 会与并发读撞锁，重试几次。

    重试只覆盖短时占用（测试与界面轮询），不掩盖真正的权限问题：
    最后一次失败照原样抛出，调用方才知道写不进去。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    last: OSError | None = None
    for attempt in range(retries):
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
            return target
        except OSError as exc:
            last = exc
            time.sleep(0.02 * (attempt + 1))
    tmp.unlink(missing_ok=True)
    assert last is not None
    raise last


def atomic_write_text(path: str | Path, text: str, *,
                      encoding: str = "utf-8", retries: int = 5) -> Path:
    return atomic_write_bytes(path, text.encode(encoding), retries=retries)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path, *, chunk: int = 1024 * 1024) -> str:
    """按块算哈希：报表 PDF 动辄几十 MB，一次性读进内存没有意义。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def current_process_started_at() -> Optional[float]:
    """当前进程的启动时刻（Unix 秒）。拿不到时返回 None，调用方退回只看 pid。

    为什么要它：Windows 的 pid 会复用。只按 pid 判断「这是自己人」会让上一次
    进程留下的 running 记录永远停在 running。manifest 里的 started_at 与本进程
    启动时刻一比，就能认出「pid 相同但其实是上一辈子」。

    Windows 走 GetProcessTimes（进程创建时间，FILETIME）；Linux 走
    /proc/self/stat 的 starttime + /proc/stat 的 btime；其他平台返回 None。
    """
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD),
                            ("dwHighDateTime", wintypes.DWORD)]

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetCurrentProcess()
            creation = FILETIME()
            exit_time = FILETIME()
            kernel = FILETIME()
            user = FILETIME()
            ok = kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_time),
                ctypes.byref(kernel), ctypes.byref(user))
            if not ok:
                return None
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            # FILETIME: 100ns since 1601-01-01；Unix 秒起点是 1970-01-01
            return ticks / 10_000_000 - 11_644_473_600.0
        if sys.platform.startswith("linux"):
            stat = Path("/proc/self/stat").read_text(encoding="ascii").split()
            start_ticks = int(stat[21])
            hz = os.sysconf("SC_CLK_TCK")
            btime = None
            for line in Path("/proc/stat").read_text(encoding="ascii").splitlines():
                if line.startswith("btime "):
                    btime = int(line.split()[1])
                    break
            if btime is None:
                return None
            return btime + start_ticks / hz
    except Exception:  # noqa: BLE001 - 取不到启动时间就退回只看 pid
        return None
    return None


__all__ = [
    "atomic_write_bytes",
    "atomic_write_text",
    "current_process_started_at",
    "sha256_bytes",
    "sha256_file",
]
