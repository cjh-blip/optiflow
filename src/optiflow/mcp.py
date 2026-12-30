r"""MCP server —— 把动作注册表挂成 AI agent 的工具集（官方 SDK，stdio）。

实现范围（说清楚，不含糊）：

- **传输**：stdio，一行一条 JSON-RPC 2.0（MCP 的 stdio 传输约定），由官方 SDK 承担：
  `mcp.server.lowlevel.Server` ＋ `mcp.server.stdio.stdio_server`。本文件**不再自己
  读写管道**——上一版的手写读行循环（readline → 手搓 JSON-RPC → print）已删除。
- **能力**：tools 子集（`tools/list` / `tools/call`）＋ SDK 自带的 `initialize` /
  `ping` / 生命周期通知。**不等于覆盖全部规范**：没有 resources / prompts /
  sampling / roots，也没有 stdio 之外的传输。够 agent 拿工具用了；要更多再补。

工具表**不是手写的**：`tools/list` 每次都遍历 `commands.COMMANDS` 现算，
所以注册表里加一条动作，MCP 侧零改动就多一个工具（壳侧 `register()` /
运行时登记的也一样，见 `_load_shell_actions`）。**唯一定义处是 `commands.py`**。

2026-12-08：删掉手写的 7 个 `optiflow_*` 工具（capabilities / pipelines /
plan_lighting / submit / job_status / job_result / job_cancel），它们与注册表能力重复
（`service.capabilities`、`workflow.*`、`plan.select_luminaire`＋`plan.summary`＋
`plan.light_backcalc`）。工具数 30 → 23，少一份必然漂移的第二声明。

stdout 只走协议（结构性保证，不靠自觉）：进 stdio 循环前把 `sys.stdout` 指到 stderr，
协议通道抓的是**进循环前的那个 fd**，此后任何模块里的 `print()` 都只能落到 stderr，
不可能污染 stdout。

运行（MCP 客户端通常自己拉起来）：

    <python> -m optiflow.mcp

自检（不连客户端，把工具清单打到 stdout 后退出）：

    <python> -m optiflow.mcp --self-check

只挂平台动作（不 import 壳侧 `app_commands` / `app_real`，工具表 = 注册表本身）：

    GUANGSHU_MCP_PLATFORM_ONLY=1 <python> -m optiflow.mcp
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import anyio
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server
    _HAS_MCP_SDK = True
except ImportError:  # pragma: no cover - minimal env without mcp/anyio
    anyio = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]
    Server = Any  # type: ignore[misc, assignment]
    stdio_server = None  # type: ignore[assignment]
    _HAS_MCP_SDK = False

from .commands import COMMANDS, Command, call


@dataclass
class _FallbackTextContent:
    type: str
    text: str

    def model_dump(self) -> Dict[str, Any]:
        return {"type": self.type, "text": self.text}


@dataclass
class _FallbackCallToolResult:
    content: List[_FallbackTextContent]
    isError: bool = False  # noqa: N815 - matches MCP protocol field name

    def model_dump(self) -> Dict[str, Any]:
        return {
            "content": [c.model_dump() for c in self.content],
            "isError": self.isError,
        }

SERVER_NAME = "optiflow"
SERVER_VERSION = "0.0.1"

#: 只挂平台动作的环境开关（值 1/true/yes/on 生效）。存在的理由：
#: 壳侧动作是**可选**的（本机没有 `app_commands.py` 时那几条根本不登记），
#: 客户端要「只拿平台这一副牌」时得有个确定的口子，而不是靠目录是否存在去猜。
PLATFORM_ONLY_ENV = "GUANGSHU_MCP_PLATFORM_ONLY"

_TRUTHY = ("1", "true", "yes", "on")


# ------------------------------------------------------------------ 工具表（生成）
def _json_schema(cmd: Command) -> Dict[str, Any]:
    """把 `Command.params` 翻成 JSON Schema。

    json 必须映射成 object/array/string 三形：漏了它，带 json 参数的动作在 AI 眼里是个
    空盒子（{}），不知道能塞什么只能猜（设计稿 G2）。Param.type 在 commands.py 已声明
    支持 json；而 json 实际接受三种形状（见 `_coerce`：字符串按「JSON 文件路径」读）——
    已解析对象、数组（如 `images`）、以及 JSON 文件的绝对路径。只写 object 会把后两种在
    schema 上判成非法，与 help 文案自相矛盾，所以列全。
    """
    type_map = {"str": "string", "path": "string", "markdown": "string",
                "int": "integer", "float": "number", "bool": "boolean",
                "json": ["object", "array", "string"]}
    props: Dict[str, Any] = {}
    required: List[str] = []
    for p in cmd.params:
        js_type = type_map.get(p.type)
        props[p.name] = ({"type": js_type} if js_type else {})
        props[p.name]["description"] = p.help or p.type
        # 默认值与有限取值必须发出去：注册表声明了却没落到 schema，模型就只能自己猜
        # 该不该填、能填哪些（AWS 判据：常用值设成默认，能枚举就别让人猜）。
        if p.default is not None:
            props[p.name]["default"] = p.default
        if p.enum:
            props[p.name]["enum"] = list(p.enum)
        if p.required:
            required.append(p.name)
    schema: Dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


def _tool_row(command_id: str, cmd: Command) -> Dict[str, Any]:
    """一条动作 → 一条 MCP 工具的对外形状（不含 handler）。"""
    return {
        "name": command_id,
        "description": f"{cmd.description}｜返回 {cmd.returns}",
        "inputSchema": _json_schema(cmd),
    }


def _derived_tools() -> Dict[str, Dict[str, Any]]:
    """**每次调用都从注册表现算**。这是「派生，不手抄」的唯一实现点。"""
    return {cid: _tool_row(cid, cmd) for cid, cmd in sorted(COMMANDS.items())}


class _ToolTable(Mapping[str, Dict[str, Any]]):
    """`TOOLS_BY_NAME` 的活视图：访问一次就读一次注册表。

    为什么不是 import 时的快照：注册表是可变的（壳侧 `import` 时登记真机动作、
    `register()` 随时加），快照会把「注册了但 MCP 看不见」变成静默缺陷。
    """

    def __getitem__(self, name: str) -> Dict[str, Any]:
        return _derived_tools()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(COMMANDS))

    def __len__(self) -> int:
        return len(COMMANDS)

    def __repr__(self) -> str:  # pragma: no cover - 只为人读
        return f"<ToolTable: {len(self)} 条，随注册表实时变化>"


class _ToolList(Sequence[Dict[str, Any]]):
    """`TOOLS` 的活视图（有序，按 id 排序），同样不缓存。"""

    def __getitem__(self, index):  # type: ignore[override]
        return list(_derived_tools().values())[index]

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        return iter(_derived_tools().values())

    def __len__(self) -> int:
        return len(COMMANDS)


TOOLS_BY_NAME: Mapping[str, Dict[str, Any]] = _ToolTable()
TOOLS: Sequence[Dict[str, Any]] = _ToolList()


def _public_tools() -> List[Dict[str, Any]]:
    """`tools/list` 的对外形状（名字 / 描述 / 入参 schema，不带 handler）。"""
    return list(_derived_tools().values())


# ---------------------------------------------------------------------- 调用派发
def build_tool_error_payload(
    error: str,
    *,
    code: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a consistent structured MCP tool error payload with ``ok=False``."""
    payload: Dict[str, Any] = {"ok": False, "error": str(error)}
    if code:
        payload["code"] = str(code)
    if isinstance(extra, dict):
        for k, v in extra.items():
            if k not in ("ok", "error", "code"):
                payload[k] = v
    return payload


def format_tool_result_dict(
    payload: Any,
    *,
    is_error: Optional[bool] = None,
) -> Dict[str, Any]:
    """Normalize a tool return payload into MCP ``CallToolResult`` dict form.

    Zero external dependency helper:
    - Any explicit ``is_error=True`` OR a dict payload with ``payload.get("ok") is False``
      yields BOTH structured JSON ``{"ok": False, "error": ...}`` AND ``isError: True``.
    - Normal successful payloads preserve their exact JSON representation with ``isError: False``.
    """
    detected_error = bool(is_error) or (
        isinstance(payload, dict) and payload.get("ok") is False
    )
    if detected_error:
        if isinstance(payload, dict):
            normalized: Any = dict(payload)
            normalized["ok"] = False
            if normalized.get("error") in (None, ""):
                normalized["error"] = str(normalized.get("message") or "tool execution failed")
        else:
            normalized = build_tool_error_payload(str(payload))
    else:
        normalized = payload
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(normalized, ensure_ascii=False, indent=2),
            }
        ],
        "isError": detected_error,
    }


def _tool_result(payload: Any, is_error: bool = False) -> Any:
    """与旧版同一形状：一个 text content，正文是 pretty JSON。

    保持这个形状不只是兼容——模型读 JSON 文本比读结构化块省事，而且测试能把
    `content[0]["text"]` 直接 `json.loads` 回来对账。
    失败路径恒同时带结构化 `{"ok": False, "error": ...}` 与 MCP 协议 `isError=True`。
    """
    formatted = format_tool_result_dict(payload, is_error=is_error)
    text = formatted["content"][0]["text"]
    err_flag = bool(formatted["isError"])
    if _HAS_MCP_SDK and types is not None:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            isError=err_flag,
        )
    return _FallbackCallToolResult(
        content=[_FallbackTextContent(type="text", text=text)],
        isError=err_flag,
    )


def call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
    """同步派发一条 tools/call。工具名不认识 = **普通工具错误**，不是协议错误。

    不认识的工具名（例如刚删掉的 `optiflow_capabilities`）走 `isError` 的 result：
    agent 读到「没有这个工具，可用的是这些」还能自己改；`-32603` 只会让它以为服务崩了
    然后放弃。这条纪律与删工具同时成立——删掉名字不等于让老客户端撞墙。
    """
    if name not in COMMANDS:
        return _tool_result(
            build_tool_error_payload(
                f"没有工具 {name!r}",
                code="UNKNOWN_TOOL",
                extra={"available": sorted(COMMANDS)},
            ),
            is_error=True,
        )
    if arguments is not None and not isinstance(arguments, dict):
        return _tool_result(
            build_tool_error_payload(
                "arguments 必须是对象，且键名与 inputSchema 一致",
                code="INVALID_ARGUMENTS",
            ),
            is_error=True,
        )
    args = {} if arguments is None else arguments
    try:
        return _tool_result(call(name, args))
    except KeyError as exc:
        return _tool_result(
            build_tool_error_payload(
                f"缺少参数或对象不存在：{exc}",
                code="MISSING_OR_NOT_FOUND",
            ),
            is_error=True,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        # OSError 也要收：`path` 类参数指向不存在的文件时，异常从 handler 里抛出来，
        # 不在这里接住就会变成 SDK 的兜底错误——那告诉模型「服务器出了个错」，而事实是
        # 「你把路径写错了」。它应该读到原因并自己改正。
        return _tool_result(
            build_tool_error_payload(
                f"{type(exc).__name__}: {exc}",
                code=type(exc).__name__,
            ),
            is_error=True,
        )
    except Exception as exc:  # noqa: BLE001 - 工具执行期任何异常都按工具失败返回 isError=True
        return _tool_result(
            build_tool_error_payload(
                f"{type(exc).__name__}: {exc}",
                code=type(exc).__name__,
            ),
            is_error=True,
        )


# -------------------------------------------------------------------- SDK 服务端
def build_server() -> Server:
    """组装 lowlevel server：两个 handler，一张现算的工具表。

    `validate_input=False` 是有意的：注册表 `call()` 是唯一校验器，它做类型收敛
    （"3" → 3，`bool` 认 "yes"/"on"）并给「哪个动作的哪个参数该填什么」的可行动报错。
    让 jsonschema 抢在前面校验，会把模型最常见的写法（数字发成字符串）判成非法，
    并且报错只剩一句 "Input validation error"，把注册表辛苦写的提示全丢掉。
    """
    if not _HAS_MCP_SDK or types is None:
        raise RuntimeError("运行 MCP stdio 服务端需要安装官方 mcp 与 anyio 依赖")
    server: Server = Server(SERVER_NAME, version=SERVER_VERSION)

    @server.list_tools()
    async def _handle_list_tools() -> List[types.Tool]:
        return [types.Tool(name=row["name"], description=row["description"],
                           inputSchema=row["inputSchema"])
                for row in _derived_tools().values()]

    @server.call_tool(validate_input=False)
    async def _handle_call_tool(name: str,
                                arguments: Optional[Dict[str, Any]] = None
                                ) -> types.CallToolResult:
        return call_tool(name, arguments)

    return server


async def _serve(server: Server, stdin_stream, stdout_stream) -> None:
    init_options = server.create_initialization_options()
    async with stdio_server(stdin=stdin_stream, stdout=stdout_stream) as (read_stream,
                                                                        write_stream):
        await server.run(read_stream, write_stream, init_options)


def _run_stdio_stdlib(in_buffer: Any, out_buffer: Any) -> int:
    """Pure-stdlib JSON-RPC 2.0 MCP stdio loop for frozen/minimal environments without mcp/anyio."""
    def _write_msg(obj: Dict[str, Any]) -> None:
        raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        out_buffer.write(raw)
        out_buffer.flush()

    reader = io.TextIOWrapper(in_buffer, encoding="utf-8", errors="replace")
    for raw_line in reader:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            _write_msg({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            })
            continue
        if not isinstance(msg, dict):
            _write_msg({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            })
            continue
        method = msg.get("method")
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if not has_id:
            # Notifications (e.g. notifications/initialized) do not receive a response.
            continue

        if method == "initialize":
            proto = str(params.get("protocolVersion") or "2024-11-05")
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            })
        elif method == "ping":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            tools = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "inputSchema": t["inputSchema"],
                }
                for t in _public_tools()
            ]
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}})
        elif method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments")
            res = call_tool(tname, targs)
            content_list = [
                {"type": str(getattr(c, "type", "text")), "text": str(getattr(c, "text", ""))}
                for c in (getattr(res, "content", None) or [])
            ]
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": content_list,
                    "isError": bool(getattr(res, "isError", False)),
                },
            })
        else:
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })
    return 0


def run_stdio() -> int:
    """起 stdio 服务。进程模型不变：一个客户端、子进程、stdout 只走协议。

    stdout 的接管顺序很关键：先把 `sys.stdout.buffer` 抓在手里交给传输层，再把
    `sys.stdout` 指到 stderr。反过来做，传输层拿到的就是 stderr，客户端一个字节都收不到。
    未安装官方 `mcp` / `anyio` 时（如打包态 `GuangshuBackend.exe`），自动回落到纯标准库
    JSON-RPC 2.0 stdio 循环。
    """
    out_buffer = getattr(sys.stdout, "buffer", None)
    in_buffer = getattr(sys.stdin, "buffer", None)
    if out_buffer is None or in_buffer is None:
        raise RuntimeError("stdio 传输需要真实的 stdin/stdout 管道；"
                           "被重定向成内存流时请走 build_server() 自己接传输")

    saved_stdout = sys.stdout
    sys.stdout = sys.stderr          # 此后任何 print() 都只能落到 stderr
    try:
        # 壳侧 import 必须发生在接管**之后**：否则壳里任何一个 import 期的 print
        # 都会成为协议流的第一行，客户端在第 1 行就解析失败。
        _load_shell_actions()
        if not _HAS_MCP_SDK or anyio is None or stdio_server is None:
            return _run_stdio_stdlib(in_buffer, out_buffer)
        stdin_stream = anyio.wrap_file(io.TextIOWrapper(in_buffer, encoding="utf-8",
                                                        errors="replace"))
        stdout_stream = anyio.wrap_file(io.TextIOWrapper(out_buffer, encoding="utf-8"))
        anyio.run(_serve, build_server(), stdin_stream, stdout_stream)
    finally:
        sys.stdout = saved_stdout
    return 0


# ------------------------------------------------------------------- 壳侧动作登记
def _load_shell_actions() -> List[str]:
    """import 壳侧动作模块，让它们的命令先进注册表（工具表随之自动多出这几条）。

    壳侧（standalone/）的 `app_commands` 登记 dialux.parse / overlay / inputs /
    one_shot，`app_real` 登记 dialux.real.* 五步。这两个模块 import 即完成登记
    （见各自 docstring 的依赖方向：app → 平台 ✓），所以这里只要 import 一次，工具表就
    自动多出这几条，零手写——与「工具表遍历注册表」是同一条路。

    三道护栏，都是「缺了不许炸」：
    - 壳目录不在 sys.path 时补上（**insert(0)**，与 app_tk.py 同一套：壳自己的
      core 必须排最前，否则会被平台 src/core 同名闭包顶掉）；
    - 每个模块单独 try/except，缺平台、缺依赖只写一句到 stderr，MCP 照常起；
    - 找不到壳目录（例如平台仓被单独拷走）直接跳过，服务不因此不可用。

    返回**这一次新登记**的动作 id（便于自检/日志说清楚多了什么）。

    **调用位置是契约的一部分**：服务进程里必须在 `sys.stdout` 已被指到 stderr
    之后再调（见 `run_stdio`）。壳里的模块在 import 期打一行 stdout，就足以让
    客户端的第 1 行 JSON 解析失败——这条有复现，不是假想。
    """
    if os.environ.get(PLATFORM_ONLY_ENV, "").strip().lower() in _TRUTHY:
        return []

    import importlib.util

    here = Path(__file__).resolve()
    env_shells: List[Path] = []
    for env_key in ("GUANGSHU_SHELL_DIR", "GUANGSHU_SHELL"):
        env_shell = os.environ.get(env_key, "").strip()
        if env_shell:
            env_shells.append(Path(env_shell).expanduser().resolve())

    # If an explicit env override is provided, strictly honor it (do not fall through
    # to importing unrelated app_commands on sys.path).
    if env_shells:
        matched_env = next((p for p in env_shells if (p / "app_commands.py").is_file()), None)
        if matched_env is None:
            print(
                f"[mcp] GUANGSHU_SHELL_DIR/GUANGSHU_SHELL 未找到 app_commands.py：{env_shells}",
                file=sys.stderr,
            )
            return []
        if str(matched_env) not in sys.path:
            sys.path.insert(0, str(matched_env))
    elif importlib.util.find_spec("app_commands") is None:
        candidates: List[Path] = []
        if len(here.parents) > 3:
            candidates.append(here.parents[3])  # 单仓：壳在仓根上一层
        if len(here.parents) > 4:
            candidates.append(here.parents[4] / "optiflow-app" / "standalone")
            candidates.append(here.parents[4] / "homework" / "optiflow-app" / "standalone")
        for shell in candidates:
            if (shell / "app_commands.py").is_file():
                if str(shell) not in sys.path:
                    sys.path.insert(0, str(shell))
                break
    before = set(COMMANDS)
    for name in ("app_commands", "app_real"):
        try:
            __import__(name)
        except Exception as exc:  # noqa: BLE001 - 缺平台/缺依赖只降级，不该让 MCP 起不来
            print(f"[mcp] 跳过壳侧动作 {name}：{type(exc).__name__}: {exc}",
                  file=sys.stderr)
    return sorted(set(COMMANDS) - before)


# --------------------------------------------------------------------------- 入口
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m optiflow.mcp",
                                     description="光枢/OptiFlow MCP server（stdio，官方 SDK）")
    parser.add_argument("--self-check", action="store_true",
                        help="打印工具清单后退出（不进入 stdio 循环）")
    args = parser.parse_args(argv)
    if args.self_check:
        # 自检不连客户端，也就没有协议通道：先补齐工具表，再打清单。
        _load_shell_actions()
        # 唯一允许往 stdout 打非协议内容的分支：没有客户端，也就没有协议通道。
        for tool in _public_tools():
            print(f"{tool['name']}: {tool['description']}")
        return 0
    return run_stdio()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
