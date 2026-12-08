# -*- coding: utf-8 -*-
"""MCP 服务端的**线上形状**：真起子进程，走真 stdio。

为什么不在进程内测：手写的 `handle_message` / `serve_stdio` 已经删了，协议现在是官方
SDK 的职责。「SDK 会不会把某句话写到 stdout」「握手顺序对不对」只有在真正的管道另一头
才看得见——进程内的任何断言都绕过了被测的那一层。

这个文件同时接手了 `tests/test_api.py` 旧 MCP 段那批测试的**意图**（那批钉的是已删的
手写实现）：握手与协议回显、通知不回、ping、工具清单形状、capabilities·limits、
unknown tool、缺必填参数、协议层报错、坏行不杀服务、stdout 纯净。
进程内那条便宜的分支（`call_tool` 直接派发）留在 test_commands.py。

客户端按 **id** 派发响应，服务端发来的合法通知（`notifications/message` 之类）单独收下：
不这么写，一条服务端通知就会把「下一条回复」错配给上一个请求，测试开始说谎。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

#: 本仓注册表当前的动作数（工具表是它的 1:1 派生，所以两个数必须相等）。
#: 加了动作就改这里——这条断言存在的意义就是逼人看见「工具数变了」。
EXPECTED_TOOLS = 23

#: 握手时声明的协议版本。服务端支持它就回同样的版本；哪天 SDK 不再支持，
#: 这个常量就该跟着升——失败在提醒我们「客户端说的版本已经过期」。
PROTOCOL_VERSION = "2024-11-05"

TIMEOUT = 120.0


class McpClient:
    """一行一条 JSON-RPC 的最小客户端（stdout 原文全部留档给纯净性断言）。"""

    def __init__(self, extra_paths: Optional[List[str]] = None,
                 platform_only: bool = True) -> None:
        env = dict(os.environ)
        parts = [str(SRC), str(ROOT)] + list(extra_paths or [])
        if env.get("PYTHONPATH"):
            parts.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(parts)
        env["PYTHONIOENCODING"] = "utf-8"
        if platform_only:
            # 只挂平台动作：壳侧动作是可选的，靠目录在不在去猜会让工具数随机器漂。
            env["GUANGSHU_MCP_PLATFORM_ONLY"] = "1"
        else:
            # 反过来：这一档要的就是「壳侧会被 import」，用来验 import 期的野 print。
            env.pop("GUANGSHU_MCP_PLATFORM_ONLY", None)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "optiflow.mcp"],
            cwd=str(ROOT), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        self.lines: List[str] = []          # stdout 每一条原文
        self.stderr: List[str] = []
        self.notifications: List[Dict[str, Any]] = []   # 服务端发来的通知（无 id）
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        self.init_reply = self.request(1, "initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "optiflow-tests", "version": "0"},
        })
        # 通知：按 MCP 约定不该有回复，所以这里只发不收。
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    # ------------------------------------------------------------------ 管道
    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.append(line)
            self._queue.put(line)
        self._queue.put(None)               # EOF：服务端没了

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr.append(line)

    def stderr_text(self) -> str:
        return "".join(self.stderr)

    def send_line(self, raw: str) -> None:
        """原样写一行（用来喂坏消息）。"""
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw + "\n")
        self.proc.stdin.flush()

    def send(self, message: Dict[str, Any]) -> None:
        self.send_line(json.dumps(message, ensure_ascii=False))

    def _next_message(self, timeout: float) -> Dict[str, Any]:
        try:
            line = self._queue.get(timeout=timeout)
        except queue.Empty:  # pragma: no cover - 只在服务端卡死时走到
            raise AssertionError(f"等 {timeout}s 没等到一行 stdout；stderr：\n{self.stderr_text()}")
        if line is None:  # pragma: no cover - 只在服务端提前退出时走到
            raise AssertionError(f"服务端关闭了 stdout；stderr：\n{self.stderr_text()}")
        return json.loads(line)

    def wait_for(self, request_id: Any, timeout: float = TIMEOUT) -> Dict[str, Any]:
        """等到 id 对得上的那条响应；路上的服务端通知一律收进 notifications。"""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0, (f"等 id={request_id} 的响应等超时了；"
                                  f"已收到的通知：{self.notifications}")
            message = self._next_message(remaining)
            if message.get("id") == request_id and ("result" in message or "error" in message):
                return message
            self.notifications.append(message)

    def request(self, request_id: Any, method: str,
                params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        return self.wait_for(request_id)

    def pump(self, seconds: float = 0.5) -> List[Dict[str, Any]]:
        """把接下来 seconds 内到的行收下（不期待响应），返回这一批。"""
        end = time.monotonic() + seconds
        got: List[Dict[str, Any]] = []
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return got
            try:
                line = self._queue.get(timeout=remaining)
            except queue.Empty:
                return got
            if line is None:  # pragma: no cover
                raise AssertionError(f"服务端关闭了 stdout；stderr：\n{self.stderr_text()}")
            message = json.loads(line)
            self.notifications.append(message)
            got.append(message)

    def wait(self, timeout: float = 15.0) -> int:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.close()
        except OSError:  # pragma: no cover
            pass
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:  # pragma: no cover - 关不掉 stdin 就是缺陷
            self.proc.kill()
            raise


@pytest.fixture(scope="module")
def client():
    c = McpClient()
    try:
        yield c
    finally:
        c.wait()


# ------------------------------------------------------------ 1. 握手与生命周期
def test_initialize_handshake(client: McpClient) -> None:
    """握手回显客户端要的协议版本，并声明 tools 能力——少了它客户端不会问工具。"""
    result = client.init_reply["result"]
    assert result["serverInfo"]["name"] == "optiflow"
    assert result["protocolVersion"] == PROTOCOL_VERSION
    assert "tools" in result["capabilities"]


def test_notification_gets_no_reply(client: McpClient) -> None:
    """通知按约定没有回复。回了就是协议违规：客户端会把回包错配到下一条请求上。"""
    before = len(client.lines)
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    time.sleep(0.4)
    assert len(client.lines) == before, f"通知竟然有回复：{client.lines[before:]}"


def test_ping_is_answered(client: McpClient) -> None:
    assert client.request(2, "ping")["result"] == {}


# ------------------------------------------------------- 2. 工具表：派生，且已瘦身
def test_tools_list_is_derived_from_the_registry(client: McpClient) -> None:
    from optiflow.commands import COMMANDS

    reply = client.request(3, "tools/list")
    tools = reply["result"]["tools"]
    names = [t["name"] for t in tools]

    assert len(names) == len(set(names)), "工具名重复"
    assert len(names) == EXPECTED_TOOLS
    assert set(names) == set(COMMANDS), "工具表与注册表不 1:1（有人手抄了第二份声明？）"

    # 7 个手写工具已删；删干净的意思是「名字不在清单里」，不是「调用时才报错」。
    legacy = [n for n in names if n.startswith("optiflow_")]
    assert not legacy, f"旧的 optiflow_* 工具还在：{legacy}"
    assert "service.capabilities" in names and "plan.summary" in names

    for tool in tools:
        # description 必须是字符串：写成元组会被序列化成 JSON 数组，违反 MCP schema，
        # 而 MCP 客户端只会告诉你「工具有问题」，不会告诉你哪里有问题。
        assert isinstance(tool["description"], str) and tool["description"], tool["name"]
        assert isinstance(tool["inputSchema"], dict)
        assert tool["inputSchema"]["type"] == "object", tool["name"]
        assert "handler" not in tool, "对外清单不该泄露内部 handler"
    # 整张清单必须能原样过一遍 JSON（元组/自定义对象都会在这里露馅）
    assert json.loads(json.dumps({"tools": tools}, ensure_ascii=False))["tools"] == tools


def test_tool_table_follows_the_registry_at_runtime() -> None:
    """注册表里加一条，工具表立刻多一条——不需要改 mcp.py、不需要重启。

    这是「派生而非手抄」的可执行证据：另一条 worker 今天往 commands.py 加动作，
    这里不必动一个字。
    """
    from optiflow.commands import COMMANDS, Command, Param
    from optiflow.mcp import TOOLS_BY_NAME, _public_tools, call_tool

    probe = "probe.derived"
    COMMANDS[probe] = Command(
        id=probe, handler=lambda **_: {"ok": True}, group="meta",
        description="探针", returns="{ok}",
        params=(Param("times", "int", required=False, default=2, help="次数"),),
    )
    try:
        assert probe in TOOLS_BY_NAME
        schema = TOOLS_BY_NAME[probe]["inputSchema"]
        assert schema["properties"]["times"]["default"] == 2
        assert probe in {t["name"] for t in _public_tools()}
        assert call_tool(probe, {}).isError is False
    finally:
        COMMANDS.pop(probe, None)
    assert probe not in TOOLS_BY_NAME, "注册表删了，工具表还留着快照"


# --------------------------------------------------------- 3. 真实调用往返与出错形状
def test_tools_call_round_trip(client: McpClient) -> None:
    reply = client.request(4, "tools/call",
                           {"name": "service.capabilities", "arguments": {}})
    result = reply["result"]
    assert result["isError"] is False, result
    payload = json.loads(result["content"][0]["text"])
    assert payload["commands"], "能力目录里没有动作"
    assert payload["adapters"], "能力目录里没有适配器"
    for cap in payload["adapters"]:
        assert cap["limits"], f"{cap.get('name')} 没有声明 limits"


def test_missing_required_argument_is_a_tool_error(client: McpClient) -> None:
    """少给必填参数 = isError 的工具结果，正文点名缺哪个，不是协议错误。"""
    reply = client.request(5, "tools/call", {"name": "plan.summary", "arguments": {}})
    assert "error" not in reply, f"落进协议层了：{reply}"
    result = reply["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert "plan.summary" in payload["error"] and "缺必填参数" in payload["error"]


def test_removed_legacy_name_is_a_normal_unknown_tool_error(client: McpClient) -> None:
    """删掉的名字撞上来：普通工具错误 + 会话还活着，不是崩溃、不是 -32603。"""
    reply = client.request(6, "tools/call",
                           {"name": "optiflow_capabilities", "arguments": {}})
    assert "error" not in reply, f"落进协议层了（客户端会以为服务崩了）：{reply}"
    result = reply["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert "没有工具" in payload["error"] and "optiflow_capabilities" in payload["error"]
    assert "optiflow_capabilities" not in payload["available"]
    assert "service.capabilities" in payload["available"]
    assert client.request(7, "ping")["result"] == {}, "一次错调用把会话搞死了"


def test_protocol_error_carries_the_request_id(client: McpClient) -> None:
    """未实现的方法必须回**带 id 的**协议错误。

    旧手写层自己查字典，回 -32601 method not found；SDK 1.29.1 在请求模型校验阶段就
    拒了，回 -32602 "Invalid request parameters"。code 是哪个不重要（都合法、都能让
    客户端把错误配回对的请求），**带 id、不静默、不崩**才是这条要钉的东西。
    这里钉住具体值，是为了哪天它变了有人看见、并且是有意改的。
    """
    reply = client.request(8, "bogus/method")
    assert reply["id"] == 8, "错误没带 id，客户端没法把错误配回请求"
    assert reply["error"]["code"] == -32602, reply
    assert reply["error"]["message"], "错误没有可读信息"
    assert client.request(9, "ping")["result"] == {}, "一次协议错误把会话搞死了"


def test_malformed_line_does_not_kill_the_session(client: McpClient) -> None:
    """一行坏消息不能杀掉服务。

    实测（SDK 1.29.1）：坏行没有 id，SDK 不发 error 响应，而是发一条
    `notifications/message`（level=error, logger=mcp.server.exception_handler）解释这次
    解析失败，然后继续读 stdin。旧手写层回的是 -32700 —— 那是我们自己实现的形状，
    SDK 换掉了。真正影响可用性的是「服务还在不在」，所以这里钉那条。
    """
    client.send_line("{not json")
    client.pump(0.5)                     # 坏行引发的行（若有）收下，不当作响应
    assert client.request(10, "ping")["result"] == {}, "一行坏消息把服务端打死了"


# ------------------------------------------------- 4. stdout 纯净（要放在最后跑）
def test_stdout_carries_nothing_but_jsonrpc(client: McpClient) -> None:
    """进程吐出的每一行都必须能解析成 JSON-RPC 2.0。

    一个野 `print()`（依赖的 warnings、SDK 的日志、壳侧的调试行）就会让客户端读到
    半条消息然后整条连接报废——这是 MCP 服务端最典型的「本地好好的，接上就断」。

    合法形状有两种：响应（id ＋ result/error）与服务端通知（method，无 id）。二者都是
    协议流量；除此以外任何一个字符都是污染。
    """
    assert client.lines, "一条 stdout 都没有，服务端根本没说话"
    bad = []
    for raw in client.lines:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            bad.append(f"非 JSON 行：{raw!r}（{exc.msg}）")
            continue
        if message.get("jsonrpc") != "2.0":
            bad.append(f"不是 JSON-RPC 2.0：{raw!r}")
        elif "result" in message or "error" in message:
            if "id" not in message:
                bad.append(f"响应没有 id：{raw!r}")
        elif "method" not in message:
            bad.append(f"既不是响应也不是通知：{raw!r}")
    assert not bad, ("stdout 被污染了：\n" + "\n".join(bad)
                     + "\n\nstderr（日志该去的地方）：\n" + client.stderr_text())



def test_shell_import_cannot_print_onto_the_protocol_stream(tmp_path) -> None:
    """壳侧模块在 import 期打的一行，绝不能落到 stdout。

    实测过的真事：`_load_shell_actions()` 早先跑在 `sys.stdout = sys.stderr` 之前
    （main() 里、run_stdio() 前两帧），壳里任何 import 期的 print 都会成为协议流的
    第一行，客户端在第 1 行就放弃。现在 import 发生在接管之后。

    为了这条不空转（否则「假壳根本没被 import」也会通过）：标记必须**出现在 stderr**
    证明模块真的被导进来了，且**不出现在 stdout**。标记都带 flush=True——不带的话它
    会被管道缓冲吞掉，测试会假绿。
    """
    (tmp_path / "app_commands.py").write_text(
        "import sys\n"
        "print('MARKER-STDOUT-AT-IMPORT', flush=True)\n"
        "print('MARKER-STDERR-AT-IMPORT', file=sys.stderr, flush=True)\n",
        encoding="utf-8")

    probe = McpClient(extra_paths=[str(tmp_path)], platform_only=False)
    try:
        assert probe.init_reply["result"]["serverInfo"]["name"] == "optiflow"
        probe.pump(0.4)                       # 把可能迟到的行收干净
        stdout_all = "".join(probe.lines)
        stderr_all = probe.stderr_text()
    finally:
        probe.wait()

    assert "MARKER-STDERR-AT-IMPORT" in stderr_all, (
        "假壳没被 import，这条测试等于空转；stderr：\n" + stderr_all)
    assert "MARKER-STDOUT-AT-IMPORT" not in stdout_all, (
        "壳侧 import 期的 print 落到了协议流上：\n" + stdout_all)
    for raw in probe.lines:               # 顺带再确认每行仍是合法 JSON-RPC
        assert json.loads(raw).get("jsonrpc") == "2.0", raw
