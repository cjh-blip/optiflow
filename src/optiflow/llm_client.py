# -*- coding: utf-8 -*-
"""LLM HTTP 客户端：支持 OpenAI 兼容网关与原生 Google Gemini Interactions API。

设计纪律：
- 仅使用 Python 标准库 ``urllib.request`` 与 ``json``，零额外运行时依赖，PyInstaller 打包友好；
  若当前环境已安装官方 ``google-genai`` SDK，Gemini 路径可自动优先使用 SDK。
- 访问本机回环地址（``127.0.0.1`` / ``localhost`` / ``::1``）显式清空环境代理
  （``ProxyHandler({})``），避免本机系统代理截断 Magpie / Ollama 本地网关。
- 绝不在代码或错误日志中硬编码、回显密钥或 Token；仅从调用方显式配置或环境变量读取。
- 无显式启用且无 ``GUANGSHU_LLM_*`` 配置时保持离线确定性模式（即便宿主环境存在
  ``GEMINI_API_KEY`` 也不擅自外发请求）。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Union

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)

GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"
GEMINI_DEFAULT_MODEL = "gemini-helium"
GEMINI_API_REVISION = "2026-05-20"
OPENAI_DEFAULT_MODEL = "group/deepseek"

LLM_PRESETS: Dict[str, Dict[str, Any]] = {
    "magpie": {
        "id": "magpie",
        "label": "本地 Magpie 网关",
        "provider": "openai_compat",
        "base_url": "http://127.0.0.1:3425/v1",
        "model": "group/deepseek",
        "requires_api_key": False,
        "local": True,
    },
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek 官方 API",
        "provider": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "requires_api_key": True,
        "local": False,
    },
    "qwen": {
        "id": "qwen",
        "label": "通义千问 (DashScope)",
        "provider": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "requires_api_key": True,
        "local": False,
    },
    "openai": {
        "id": "openai",
        "label": "OpenAI",
        "provider": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "requires_api_key": True,
        "local": False,
    },
    "gemini": {
        "id": "gemini",
        "label": "Google Gemini (Interactions API)",
        "provider": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-helium",
        "requires_api_key": True,
        "local": False,
    },
    "ollama": {
        "id": "ollama",
        "label": "本地 Ollama",
        "provider": "openai_compat",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
        "requires_api_key": False,
        "local": True,
    },
    "custom": {
        "id": "custom",
        "label": "自定义 OpenAI 兼容网关",
        "provider": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "requires_api_key": True,
        "local": False,
    },
}

LIGHTING_GLOSSARY: Dict[str, str] = {
    "Eav": "平均照度 / 维持平均照度（单位 lx），工作面全部测点照度的算术平均值，用于核对房间基础亮度是否达标。",
    "U0": "照度均匀度（Emin / Eav，无量纲 0~1），衡量工作面明暗过渡是否平顺，办公/会议室通常要求 >= 0.60。",
    "LPD": "照明功率密度（单位 W/m²），单位面积照明安装功率（含镇流器/驱动功耗），用于核对节能现行值与目标值。",
    "UGR": "统一眩光值（Unified Glare Rating），评价室内直接不舒适眩光，常见限值为 19（办公/会议/教室）或 22。",
    "C0": "配光曲线 C0 参考平面及安装朝向角（°），决定非对称/条形/偏光灯具主光束投射方向，错转 90° 会显著拉低 U0。",
    "DALI": "数字可寻址照明接口（IEC 62386），支持单灯/分组精细调光与场景控制，可在不换灯具前提下压缩过照与 LPD。",
    "CRI/Ra": "一般显色指数（满分 100），反映光源还原物体真实色彩的能力，长期工作/会议场所通常要求 Ra >= 80。",
    "CCT": "相关色温（单位 K），如 3000K 暖白、4000K 中性白、5000K 冷白，影响视觉氛围与光效。",
    "MF": "维护系数（Maintenance Factor），考虑光源光衰与灯具/房间积尘的折减系数，室内清洁环境通常取 0.80（GB/T 50034-2024 4.1.4）。",
    "IES": "北美照明工程学会光度数据文件（.ies），记录灯具空间光强分布、光通量与功率，是点对点照度计算和 DIALux 仿真的光度依据。",
    "STF": "DIALux 标准传输格式（.stf），用于向 DIALux 传递房间几何轮廓、净高、反射比与灯位坐标。",
    "GB/T 50034-2024": "现行中国国家标准《建筑照明设计标准》，规定各类建筑空间的 Eav、U0、UGR、Ra、LPD 等限值与维护系数口径。",
    "S/Hm": "灯具距高比（灯具间距 S 与安装计算高度 Hm 之比），超过灯具最大允许距高比时会在灯间形成明显暗区。",
}


def get_lighting_glossary_prompt() -> str:
    """生成可直接注入大模型 system prompt 的照明专业术语速查段。"""
    lines = ["【照明工程核心术语表（GB/T 50034-2024 口径）】"]
    for term, desc in LIGHTING_GLOSSARY.items():
        lines.append(f"- {term}：{desc}")
    return "\n".join(lines)


def get_llm_preset(name: str) -> Optional[Dict[str, Any]]:
    """按预设名获取配置副本（大小写不敏感），不存在返回 None。"""
    key = str(name or "").strip().lower()
    preset = LLM_PRESETS.get(key)
    return dict(preset) if preset is not None else None


_GOOGLE_OFFICIAL_HOSTS = {"generativelanguage.googleapis.com"}


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in _LOCAL_HOSTS


def _is_google_official_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in _GOOGLE_OFFICIAL_HOSTS


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    if _is_loopback_url(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def _redact_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _gemini_endpoint(base_url: str, suffix: str) -> str:
    base = (base_url or GEMINI_DEFAULT_BASE_URL).strip().rstrip("/")
    clean_suffix = suffix.lstrip("/")
    if base.endswith("/v1") or base.endswith("/v1beta"):
        return f"{base}/{clean_suffix}"
    return f"{base}/v1/{clean_suffix}"


def resolve_llm_config(override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """合并显式传入与环境变量配置；未配置或未启用时 ``configured=False``。

    关键防回归约束：仅在显式传入 ``provider="gemini"``、``GUANGSHU_LLM_PROVIDER="gemini"``、
    Google 官方 ``base_url`` 或显式 ``gemini-*`` / ``gemma-*`` 模型名时才切换为 ``gemini``；
    否则默认保持 ``openai_compat``，避免宿主机 ``GEMINI_API_KEY`` 污染离线基线测试。
    """
    ov = dict(override or {})
    preset_key = str(ov.get("preset") or "").strip().lower()
    preset = LLM_PRESETS.get(preset_key) if preset_key else None
    if preset is not None:
        if not str(ov.get("provider") or "").strip():
            ov["provider"] = preset["provider"]
        if not str(ov.get("base_url") or "").strip():
            ov["base_url"] = preset["base_url"]
        if not str(ov.get("model") or "").strip():
            ov["model"] = preset["model"]

    has_env_gemini_key = bool(
        (os.environ.get("GEMINI_API_KEY") or "").strip()
        or (os.environ.get("GOOGLE_API_KEY") or "").strip()
    )

    raw_provider = str(ov.get("provider") or os.environ.get("GUANGSHU_LLM_PROVIDER") or "").strip().lower()
    raw_base_url = str(ov.get("base_url") or os.environ.get("GUANGSHU_LLM_BASE_URL") or "").strip().rstrip("/")
    raw_model = str(ov.get("model") or os.environ.get("GUANGSHU_LLM_MODEL") or "").strip()
    explicit_model = str(ov.get("model") or "").strip()

    if raw_provider == "gemini":
        provider = "gemini"
    elif raw_provider in ("openai", "openai_compat", "openai-compatible"):
        provider = "openai_compat"
    elif "generativelanguage.googleapis.com" in raw_base_url.lower():
        provider = "gemini"
    elif (
        explicit_model.lower().startswith(("gemini-", "gemma-"))
        and (not raw_base_url or "generativelanguage.googleapis.com" in raw_base_url.lower())
    ):
        provider = "gemini"
    else:
        provider = "openai_compat"

    if provider == "gemini":
        base_url = raw_base_url or GEMINI_DEFAULT_BASE_URL
        model = raw_model or GEMINI_DEFAULT_MODEL
        api_key = str(
            ov.get("api_key")
            or os.environ.get("GUANGSHU_LLM_API_KEY")
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or ""
        ).strip()
    else:
        base_url = raw_base_url
        model = raw_model or OPENAI_DEFAULT_MODEL
        api_key = str(ov.get("api_key") or os.environ.get("GUANGSHU_LLM_API_KEY") or "").strip()

    enabled_raw = ov.get("enabled")
    if enabled_raw is None:
        env_en = os.environ.get("GUANGSHU_LLM_ENABLED")
        enabled = True if env_en is None else str(env_en).strip().lower() in ("1", "true", "yes", "on")
    else:
        enabled = bool(enabled_raw)

    if provider == "gemini":
        configured = bool(enabled and api_key and model)
    elif preset is not None and bool(preset.get("requires_api_key")):
        configured = bool(enabled and base_url and model and api_key)
    else:
        configured = bool(enabled and base_url and model)

    return {
        "provider": provider,
        "configured": configured,
        "enabled": enabled,
        "base_url": base_url,
        "model": model,
        "has_api_key": bool(api_key),
        "has_env_gemini_key": has_env_gemini_key,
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


def _gemini_extract_text(raw: Dict[str, Any]) -> str:
    """从 Gemini Interactions 响应中提取最终 ``model_output`` 文本。"""
    steps = raw.get("steps")
    if isinstance(steps, list):
        for step in reversed(steps):
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            content = step.get("content")
            if isinstance(content, list):
                parts = [
                    str(item.get("text") or "")
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                if parts:
                    return "".join(parts)
            elif isinstance(content, str) and content:
                return content

    # 兼容旧 outputs 数组结构
    outputs = raw.get("outputs")
    if isinstance(outputs, list):
        parts = [
            str(item.get("text") or "")
            for item in outputs
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        if parts:
            return "".join(parts)
    return ""


def _call_gemini_interaction(
    input_payload: Union[str, List[Dict[str, Any]]],
    *,
    system_instruction: str = "",
    config: Optional[Dict[str, Any]] = None,
    response_schema: Optional[Dict[str, Any]] = None,
    previous_interaction_id: Optional[str] = None,
    temperature: float = 0.1,
    thinking_level: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """调用 Gemini Interactions API（已装 ``google-genai`` SDK 优先，否则走标准库 REST）。"""
    cfg = resolve_llm_config(config)
    if not cfg["configured"]:
        return {"ok": False, "code": "llm_unconfigured", "error": "Gemini 未启用或缺少 API Key"}

    gen_cfg: Dict[str, Any] = {"temperature": float(temperature)}
    if thinking_level:
        gen_cfg["thinking_level"] = str(thinking_level).strip()

    kwargs: Dict[str, Any] = {
        "model": cfg["model"],
        "input": input_payload,
        "generation_config": gen_cfg,
    }
    if system_instruction:
        kwargs["system_instruction"] = system_instruction
    if response_schema:
        kwargs["response_format"] = {
            "type": "text",
            "mime_type": "application/json",
            "schema": response_schema,
        }
    if previous_interaction_id:
        kwargs["previous_interaction_id"] = str(previous_interaction_id).strip()

    # 通道 1：优先使用官方 google-genai SDK（若已安装且指向官方端点）
    if _is_google_official_url(cfg["base_url"]):
        try:
            from google import genai  # type: ignore[import-not-found]
        except ImportError:
            genai = None
        if genai is not None:
            try:
                client = genai.Client(api_key=cfg["api_key"])
                interaction = client.interactions.create(**kwargs)
                return {
                    "ok": True,
                    "provider": "gemini",
                    "model": cfg["model"],
                    "transport": "google-genai-sdk",
                    "interaction_id": getattr(interaction, "id", None),
                    "text": str(getattr(interaction, "output_text", None) or ""),
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "code": "llm_unreachable",
                    "provider": "gemini",
                    "error": _redact_secret(f"Gemini SDK 调用失败：{exc}", cfg["api_key"]),
                }

    # 通道 2：纯标准库 Interactions REST API（零额外依赖，PyInstaller 友好）
    url = _gemini_endpoint(cfg["base_url"], "interactions")
    req = urllib.request.Request(
        url,
        data=json.dumps(kwargs, ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("x-goog-api-key", cfg["api_key"])
    req.add_header("Api-Revision", GEMINI_API_REVISION)

    try:
        with _build_opener(url).open(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:
            detail = ""
        msg = f"Gemini HTTP {exc.code}：{detail or exc.reason}"
        return {"ok": False, "code": "llm_unreachable", "provider": "gemini", "error": _redact_secret(msg, cfg["api_key"])}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "code": "llm_unreachable",
            "provider": "gemini",
            "error": _redact_secret(f"调用 Gemini Interactions API 失败：{exc}", cfg["api_key"]),
        }

    return {
        "ok": True,
        "provider": "gemini",
        "model": cfg["model"],
        "transport": "interactions-rest",
        "interaction_id": raw.get("id") if isinstance(raw, dict) else None,
        "text": _gemini_extract_text(raw) if isinstance(raw, dict) else "",
    }


def probe_llm(config: Optional[Dict[str, Any]] = None, *, timeout: float = 5.0) -> Dict[str, Any]:
    """只读探测大模型端点可用性（支持 OpenAI 兼容 ``/models`` 与 Gemini ``/v1/models``）。"""
    cfg = resolve_llm_config(config)
    if cfg["provider"] == "gemini":
        if not cfg["api_key"]:
            return {
                "ok": False,
                "provider": "gemini",
                "configured": False,
                "base_url": cfg["base_url"],
                "model": cfg["model"],
                "models_count": 0,
                "error": "未配置 Gemini API Key（可在设置中填入或设环境变量 GEMINI_API_KEY）",
            }
        url = _gemini_endpoint(cfg["base_url"], "models")
        req = urllib.request.Request(url, method="GET")
        req.add_header("x-goog-api-key", cfg["api_key"])
        try:
            with _build_opener(url).open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            raw_models = data.get("models") if isinstance(data, dict) and isinstance(data.get("models"), list) else []
            names: List[str] = []
            for m in raw_models:
                if isinstance(m, dict) and m.get("name"):
                    n = str(m["name"])
                    names.append(n[7:] if n.startswith("models/") else n)
            return {
                "ok": True,
                "provider": "gemini",
                "configured": cfg["configured"],
                "base_url": cfg["base_url"],
                "model": cfg["model"],
                "models_count": len(raw_models),
                "models": names[:8],
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "provider": "gemini",
                "configured": cfg["configured"],
                "base_url": cfg["base_url"],
                "model": cfg["model"],
                "models_count": 0,
                "error": _redact_secret(f"Gemini 网关不可达：{exc}", cfg["api_key"]),
            }

    if not cfg["base_url"]:
        return {
            "ok": False,
            "provider": "openai_compat",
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
            "provider": "openai_compat",
            "configured": True,
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "models_count": len(models),
            "models": [str(m.get("id") or "") for m in models[:8] if isinstance(m, dict)],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "provider": "openai_compat",
            "configured": cfg["configured"],
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "models_count": 0,
            "error": _redact_secret(f"网关不可达：{exc}", cfg["api_key"]),
        }


def _openai_chat_json(
    messages: List[Dict[str, Any]],
    *,
    cfg: Dict[str, Any],
    timeout: float = 15.0,
    temperature: float = 0.1,
) -> Dict[str, Any]:
    url = f"{cfg['base_url']}/chat/completions"
    body = {
        "model": cfg["model"],
        "temperature": float(temperature),
        "messages": messages,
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
        return {"ok": False, "code": "llm_unreachable", "error": _redact_secret(f"调用大模型失败：{exc}", cfg["api_key"])}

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
    return {"ok": True, "provider": "openai_compat", "model": cfg["model"], "data": parsed}


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    config: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
    temperature: float = 0.1,
    thinking_level: Optional[str] = None,
    response_schema: Optional[Dict[str, Any]] = None,
    previous_interaction_id: Optional[str] = None,
) -> Dict[str, Any]:
    """调用大模型并解析严格 JSON 对象；任何失败安全降级不抛异常。"""
    cfg = resolve_llm_config(config)
    if not cfg["configured"]:
        return {"ok": False, "code": "llm_unconfigured", "error": "大模型未启用或未配置"}

    if cfg["provider"] == "gemini":
        res = _call_gemini_interaction(
            user_prompt,
            system_instruction=system_prompt,
            config=cfg,
            response_schema=response_schema,
            previous_interaction_id=previous_interaction_id,
            temperature=temperature,
            thinking_level=thinking_level,
            timeout=timeout,
        )
        if not res.get("ok"):
            return res
        content = str(res.get("text") or "")
        parsed = _extract_json_object(content)
        if parsed is None:
            return {
                "ok": False,
                "code": "llm_invalid_json",
                "provider": "gemini",
                "interaction_id": res.get("interaction_id"),
                "error": "Gemini 输出未能解析为合法 JSON 对象",
                "raw_preview": content[:240],
            }
        return {
            "ok": True,
            "provider": "gemini",
            "model": cfg["model"],
            "transport": res.get("transport"),
            "interaction_id": res.get("interaction_id"),
            "data": parsed,
        }

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    return _openai_chat_json(messages, cfg=cfg, timeout=timeout, temperature=temperature)


def chat_multimodal_json(
    system_prompt: str,
    user_prompt: str,
    attachments: Sequence[Dict[str, Any]],
    *,
    config: Optional[Dict[str, Any]] = None,
    timeout: float = 60.0,
    temperature: float = 0.2,
    thinking_level: Optional[str] = None,
    response_schema: Optional[Dict[str, Any]] = None,
    previous_interaction_id: Optional[str] = None,
) -> Dict[str, Any]:
    """调用多模态大模型（图片 / PDF 文档）并解析严格 JSON 对象。

    ``attachments`` 每项格式：``{"type": "image"|"document", "mime_type": str, "data_b64": str}``。
    """
    cfg = resolve_llm_config(config)
    if not cfg["configured"]:
        return {"ok": False, "code": "llm_unconfigured", "error": "大模型未启用或未配置"}

    if cfg["provider"] == "gemini":
        input_items: List[Dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for att in attachments:
            att_type = str(att.get("type") or "image").strip().lower()
            mime_type = str(att.get("mime_type") or "").strip().lower()
            data_b64 = str(att.get("data_b64") or "").strip()
            if not data_b64 or not mime_type:
                continue
            if att_type not in ("image", "document"):
                att_type = "document" if mime_type == "application/pdf" else "image"
            input_items.append({"type": att_type, "data": data_b64, "mime_type": mime_type})

        payload: Union[str, List[Dict[str, Any]]] = input_items if len(input_items) > 1 else user_prompt
        res = _call_gemini_interaction(
            payload,
            system_instruction=system_prompt,
            config=cfg,
            response_schema=response_schema,
            previous_interaction_id=previous_interaction_id,
            temperature=temperature,
            thinking_level=thinking_level,
            timeout=timeout,
        )
        if not res.get("ok"):
            return res
        content = str(res.get("text") or "")
        parsed = _extract_json_object(content)
        if parsed is None:
            return {
                "ok": False,
                "code": "llm_invalid_json",
                "provider": "gemini",
                "interaction_id": res.get("interaction_id"),
                "error": "Gemini 多模态输出未能解析为合法 JSON 对象",
                "raw_preview": content[:240],
            }
        return {
            "ok": True,
            "provider": "gemini",
            "model": cfg["model"],
            "transport": res.get("transport"),
            "interaction_id": res.get("interaction_id"),
            "data": parsed,
        }

    # OpenAI 兼容网关多模态回退（仅支持图片，不支持 PDF 文档块）
    if any(
        str(att.get("type") or "").lower() == "document"
        or str(att.get("mime_type") or "").lower() == "application/pdf"
        for att in attachments
    ):
        return {
            "ok": False,
            "code": "pdf_requires_gemini",
            "error": "PDF 文档视觉审图需启用 Google Gemini (Interactions API)",
        }

    user_parts: List[Dict[str, Any]] = [{"type": "text", "text": user_prompt}]
    for att in attachments:
        mime_type = str(att.get("mime_type") or "image/png").strip().lower()
        data_b64 = str(att.get("data_b64") or "").strip()
        if not data_b64:
            continue
        user_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{data_b64}"},
            }
        )

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_parts if len(user_parts) > 1 else user_prompt},
    ]
    return _openai_chat_json(messages, cfg=cfg, timeout=timeout, temperature=temperature)
