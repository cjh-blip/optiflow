# -*- coding: utf-8 -*-
"""OpenAI-compatible LLM HTTP 客户端（纯 Python 标准库，无模型时 100% 确定性退回）。

设计纪律：
- 仅使用 ``urllib.request`` 与 ``json``，零额外运行时依赖，PyInstaller 打包友好。
- 访问本机回环地址（``127.0.0.1`` / ``localhost`` / ``::1``）显式清空环境代理
  （``ProxyHandler({})``），避免本机系统代理截断 Magpie / Ollama 本地网关。
- 绝不在代码中硬编码密钥或 Token；仅从调用方显式配置或环境变量读取。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in _LOCAL_HOSTS


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    if _is_loopback_url(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def resolve_llm_config(override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """合并显式传入与环境变量配置；未配置或未启用时 ``configured=False``。"""
    ov = dict(override or {})
    base_url = str(ov.get("base_url") or os.environ.get("GUANGSHU_LLM_BASE_URL") or "").strip().rstrip("/")
    model = str(ov.get("model") or os.environ.get("GUANGSHU_LLM_MODEL") or "group/deepseek").strip()
    api_key = str(ov.get("api_key") or os.environ.get("GUANGSHU_LLM_API_KEY") or "").strip()

    enabled_raw = ov.get("enabled")
    if enabled_raw is None:
        env_en = os.environ.get("GUANGSHU_LLM_ENABLED")
        enabled = True if env_en is None else str(env_en).strip().lower() in ("1", "true", "yes", "on")
    else:
        enabled = bool(enabled_raw)

    configured = bool(enabled and base_url and model)
    return {
        "configured": configured,
        "enabled": enabled,
        "base_url": base_url,
        "model": model,
        "has_api_key": bool(api_key),
        "api_key": api_key,
    }


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return None
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def probe_llm(config: Optional[Dict[str, Any]] = None, *, timeout: float = 3.0) -> Dict[str, Any]:
    """只读探测大模型端点 ``GET <base_url>/models`` 可用性。"""
    cfg = resolve_llm_config(config)
    if not cfg["base_url"]:
        return {
            "ok": False,
            "configured": False,
            "base_url": "",
            "model": cfg["model"],
            "models_count": 0,
            "error": "未配置大模型网关地址（当前运行在 100% 离线确定性模式）",
        }
    url = f"{cfg['base_url']}/models"
    req = urllib.request.Request(url, method="GET")
    if cfg["api_key"]:
        req.add_header("Authorization", f"Bearer {cfg['api_key']}")
    try:
        with _build_opener(url).open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
        return {
            "ok": True,
            "configured": True,
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "models_count": len(models),
            "models": [str(m.get("id") or "") for m in models[:8] if isinstance(m, dict)],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "configured": cfg["configured"],
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "models_count": 0,
            "error": f"网关不可达：{exc}",
        }


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    config: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
    temperature: float = 0.1,
) -> Dict[str, Any]:
    """调用 Chat Completions 并解析严格 JSON 对象；任何失败安全降级不抛异常。"""
    cfg = resolve_llm_config(config)
    if not cfg["configured"]:
        return {"ok": False, "code": "llm_unconfigured", "error": "大模型未启用或未配置"}

    url = f"{cfg['base_url']}/chat/completions"
    body = {
        "model": cfg["model"],
        "temperature": float(temperature),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    if cfg["api_key"]:
        req.add_header("Authorization", f"Bearer {cfg['api_key']}")

    try:
        with _build_opener(url).open(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "code": "llm_unreachable", "error": f"调用大模型失败：{exc}"}

    choices = raw.get("choices") if isinstance(raw, dict) else None
    content = ""
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else {}
        content = str((msg or {}).get("content") or "")

    parsed = _extract_json_object(content)
    if parsed is None:
        return {
            "ok": False,
            "code": "llm_invalid_json",
            "error": "大模型输出未能解析为合法 JSON 对象",
            "raw_preview": content[:240],
        }
    return {"ok": True, "model": cfg["model"], "data": parsed}
