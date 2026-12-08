"""推送门 ⑤「跨仓同图断言」的退出码契约（`scripts/cross_parser_parity.py`）。

为什么单钉这个：2026-11-25 → 2026-12-07 收编副本漂了 157 行，208 图纸上多出两个怪环
（2.79 m² 併合环 / 3.66 m² 跑到房间外的怪环），而这道门在没给 `GUANGSHU_DC` 时打印
「⚠ 跳过」并**退出 0**——跳过与通过退出码相同，等于没有门。现在的契约：

- 0 = 真跑过且逐字相同；或者调用方**显式**放行（`--allow-skip` / `GUANGSHU_PARITY_ALLOW_SKIP=1`）；
- 1 = 分叉、`GUANGSHU_DC` 路径不对、或一侧解析器异常；
- 2 = 没给 `GUANGSHU_DC` → **没验证**（默认不让它冒充通过）。

本文件只测退出码与那句话（不需要 dc 仓）；真跑的一致性由门自己在推送前比。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "cross_parser_parity.py"


def _run(*args, env_extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("GUANGSHU_DC", "GUANGSHU_PARITY_ALLOW_SKIP")}
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env)


def test_missing_dc_is_not_verified_and_exits_nonzero():
    """没给 GUANGSHU_DC：退出码 2、明说没跑——不许再是 0 + 「⚠ 跳过」。"""
    out = _run()
    assert out.returncode == 2, out.stdout + out.stderr
    assert "未验证" in out.stdout and "没给 GUANGSHU_DC" in out.stdout


def test_explicit_allow_skip_is_the_only_way_to_pass_without_dc():
    """显式放行两条路：`--allow-skip` 与 `GUANGSHU_PARITY_ALLOW_SKIP=1`，且输出写明是放行。"""
    flag = _run("--allow-skip")
    assert flag.returncode == 0, flag.stdout + flag.stderr
    assert "显式放行" in flag.stdout

    env = _run(env_extra={"GUANGSHU_PARITY_ALLOW_SKIP": "1"})
    assert env.returncode == 0, env.stdout + env.stderr
    assert "显式放行" in env.stdout


def test_wrong_dc_path_is_a_failure_not_a_pass(tmp_path):
    """给了一个不含 src/parser/dxf.py 的路径：1，不是 0，也不是 2。"""
    out = _run(env_extra={"GUANGSHU_DC": str(tmp_path)})
    assert out.returncode == 1, out.stdout + out.stderr
    assert "没有 src/parser/dxf.py" in out.stdout
