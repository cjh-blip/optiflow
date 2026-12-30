# -*- coding: utf-8 -*-
"""Human-approval session & CSRF guard for local OptiFlow collaboration shell.

Pure stdlib implementation:
- Ephemeral per-process random secrets (cookie_token, csrf_token) held ONLY in
  memory — never written to disk and never exposed via MCP / CLI.
- Strict loopback-only validation for Host, Origin, and Referer headers.
- Constant-time verification of HttpOnly session cookie and CSRF header.
- Never inspects or trusts any request body ``caller`` field.
- Helpers for masking secrets and recursively sanitizing settings dicts.
"""
from __future__ import annotations

import hmac
import html as html_mod
import json
import re
import secrets
from collections.abc import Mapping
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import urlsplit

COOKIE_NAME = "optiflow_human_session"
CSRF_HEADER = "X-OptiFlow-Human-Token"
LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}

_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_SENSITIVE_KEY_PARTS = ("api_key", "token", "secret", "password")
_FORBIDDEN_HOST_CHARS = ("/", "\\", "?", "#", "@")


def _get_header(headers: Any, name: str, *, join_all: bool = False) -> str | None:
    """Case-insensitive header lookup supporting Mapping and HTTPMessage."""
    if headers is None:
        return None
    target = name.lower()
    if hasattr(headers, "get_all"):
        values = headers.get_all(name)
        if not values:
            return None
        if join_all:
            return "; ".join(str(v) for v in values if v is not None)
        return str(values[0])
    if isinstance(headers, Mapping):
        collected: list[str] = []
        for k, v in headers.items():
            if str(k).lower() == target and v is not None:
                collected.append(str(v))
        if not collected:
            return None
        return "; ".join(collected) if join_all else collected[0]
    if hasattr(headers, "items"):
        collected = []
        for k, v in headers.items():
            if str(k).lower() == target and v is not None:
                collected.append(str(v))
        if not collected:
            return None
        return "; ".join(collected) if join_all else collected[0]
    return None


def _parse_host_header(raw_host: str) -> str | None:
    """Extract normalized hostname from an HTTP Host header value."""
    host = raw_host.strip()
    if not host or any(ch.isspace() for ch in host):
        return None
    if any(ch in host for ch in _FORBIDDEN_HOST_CHARS):
        return None
    # Handle bracketed IPv6, IPv4, and domain names with optional port.
    try:
        parsed = urlsplit(f"http://{host}")
        # Accessing .port validates numeric range and bracket syntax.
        _ = parsed.port
    except ValueError:
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    return hostname.lower()


def _parse_url_origin_hostname(raw_url: str) -> str | None:
    """Extract normalized hostname from an Origin or Referer header URL."""
    value = raw_url.strip()
    if not value or value.lower() == "null":
        return None
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    return hostname.lower()


class HumanApprovalGuard:
    """In-memory cookie + CSRF + loopback guard for human-only actions."""

    def __init__(self) -> None:
        self.cookie_token: str = secrets.token_urlsafe(32)
        self.csrf_token: str = secrets.token_urlsafe(32)

    def cookie_header_value(self) -> str:
        """Return Set-Cookie header value bound to this process lifetime."""
        return f"{COOKIE_NAME}={self.cookie_token}; HttpOnly; SameSite=Strict; Path=/"

    def inject_into_html(self, html: str) -> str:
        """Inject CSRF meta tag and window token script before </head>."""
        meta_val = html_mod.escape(self.csrf_token, quote=True)
        js_val = json.dumps(self.csrf_token).replace("</", "<\\/")
        snippet = (
            f'<meta name="optiflow-csrf" content="{meta_val}">'
            f"<script>window.__OPTIFLOW_HUMAN_TOKEN__ = {js_val};</script>"
        )
        match = _HEAD_CLOSE_RE.search(html)
        if match:
            return html[: match.start()] + snippet + html[match.start() :]
        return snippet + html

    def verify_request(self, headers: Any) -> tuple[bool, str]:
        """Verify loopback Host/Origin/Referer, session Cookie, and CSRF header.

        Never inspects or trusts any request body ``caller`` field.
        """
        raw_host = _get_header(headers, "Host")
        if raw_host is None or not raw_host.strip():
            return False, "missing_host"
        host = _parse_host_header(raw_host)
        if host is None or host not in LOOPBACK_HOSTNAMES:
            return False, f"non_loopback_host:{raw_host.strip()}"

        raw_origin = _get_header(headers, "Origin")
        if raw_origin is not None:
            origin_host = _parse_url_origin_hostname(raw_origin)
            if origin_host is None or origin_host not in LOOPBACK_HOSTNAMES:
                return False, f"non_loopback_origin:{raw_origin.strip()}"

        raw_referer = _get_header(headers, "Referer")
        if raw_referer is not None:
            referer_host = _parse_url_origin_hostname(raw_referer)
            if referer_host is None or referer_host not in LOOPBACK_HOSTNAMES:
                return False, f"non_loopback_referer:{raw_referer.strip()}"

        raw_cookie = _get_header(headers, "Cookie", join_all=True)
        if not raw_cookie:
            return False, "missing_cookie"
        jar: SimpleCookie[str] = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except CookieError:
            return False, "malformed_cookie"
        morsel = jar.get(COOKIE_NAME)
        if morsel is None or not morsel.value:
            return False, "missing_session_cookie"
        if not hmac.compare_digest(morsel.value, self.cookie_token):
            return False, "invalid_session_cookie"

        raw_csrf = _get_header(headers, CSRF_HEADER)
        if raw_csrf is None or not raw_csrf:
            return False, "missing_csrf_token"
        if not hmac.compare_digest(raw_csrf, self.csrf_token):
            return False, "invalid_csrf_token"

        return True, "ok"


def mask_secret(value: str) -> str:
    """Mask a secret string without leaking full value."""
    if not value:
        return ""
    v = str(value)
    if len(v) <= 8:
        return "***"
    return f"{v[:4]}...{v[-4:]}"


def _is_sensitive_key(key: str) -> bool:
    low = key.lower()
    return any(part in low for part in _SENSITIVE_KEY_PARTS)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return sanitize_settings(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    return value


def sanitize_settings(settings: dict) -> dict:
    """Recursively mask sensitive keys without mutating the input dict.

    Adds ``has_api_key: bool(raw)`` at every dict level containing ``"api_key"``.
    """
    if not isinstance(settings, dict):
        return {}
    out: dict[str, Any] = {}
    for key, raw in settings.items():
        if isinstance(raw, dict):
            out[key] = sanitize_settings(raw)
        elif isinstance(raw, list):
            out[key] = [_sanitize_value(item) for item in raw]
        elif _is_sensitive_key(str(key)) and isinstance(raw, str):
            out[key] = mask_secret(raw)
        else:
            out[key] = raw
    if "api_key" in settings:
        out["has_api_key"] = bool(settings["api_key"])
    return out


__all__ = [
    "COOKIE_NAME",
    "CSRF_HEADER",
    "LOOPBACK_HOSTNAMES",
    "HumanApprovalGuard",
    "mask_secret",
    "sanitize_settings",
]
