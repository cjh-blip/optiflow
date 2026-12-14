# -*- coding: utf-8 -*-
"""在线灯具网关 P0：本地灯库 / ieslibrary / Exa 三类检索源与按需取件。

设计纪律（与灯库、取件层一脉相承）：

- **绝不编数**：目录页的 ``energy`` 不是功率，取件前 ``power_w``/``flux_lm`` 一律
  ``None`` 且 ``flux_source="pending_fetch"``；只有下载 IES 并积分后才填真实值。
- **取证不到就照列**：``ies_ok=False`` 的条目仍出现在清单里，``note`` 写明原因，
  绝不静默丢弃。
- **不返回 traceback**：所有可预期错误统一成 ``{"ok": False, "code", "message"}``。
- **白名单 + 预算 + 魔术头三道闸**：外网取件只认 https 且 host 在白名单；单次最多
  3 件、单件及单次总字节 10 MB；HTML 中转页冒充 IES 一律拦在缓存之外。
- **代理边界**：外网请求走默认 ``urllib.request.urlopen``，继承系统代理环境变量，
  **绝不**用 ``ProxyHandler({})`` 把外网代理关掉。
- **内容寻址缓存**：落盘在 ``<cache_root>/<source>/<sha[:2]>/<sha>.ies``，先写
  ``.part`` 再原子 ``replace``；同内容已缓存则复用，不重复下载。
"""
from __future__ import annotations

import abc
import hashlib
import html as _html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from optiflow.lamp_library import IesParseError, load_lamp_library, parse_ies

# ---------------------------------------------------------------- 常量与契约

#: 外网取件默认白名单：仅这两个 host，且协议只允许 https。
DEFAULT_ALLOWED_HOSTS = {"ieslibrary.com", "www.ieslibrary.com"}

#: 单次 fetch 批处理最多件数。
MAX_FETCH_COUNT = 3

#: 单件及单次总字节上限（10 MB）。
MAX_FETCH_BYTES = 10 * 1024 * 1024

#: 缓存根目录的环境变量名。
ENV_CACHE = "GUANGSHU_LAMP_CACHE"

_IESLIB_BASE = "https://ieslibrary.com"
_IESLIB_SEARCH_URL = _IESLIB_BASE + "/browse/api/pageIes/data.json"
_EXA_SEARCH_URL = "https://api.exa.ai/search"
_DEFAULT_TIMEOUT = 15.0
_USER_AGENT = "OptiFlow-lampgate/1.0"

#: 统一条目形状（19 主字段 + 2 兼容字段），缺省置 None/""/False。
_ITEM_KEYS = (
    "item_id", "source", "source_url", "fetched_at", "manufacturer", "model",
    "lumcat", "kind", "power_w", "flux_lm", "flux_source", "cct_k", "dim_mm",
    "ies_path", "ies_sha256", "ies_bytes", "ies_ok", "note", "license_note",
    "ies_file", "download_url",
)


def _blank_item() -> Dict[str, Any]:
    item: Dict[str, Any] = {k: None for k in _ITEM_KEYS}
    item["ies_ok"] = False
    return item


def _clamp_limit(limit: Any) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = 20
    return max(1, min(50, n))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _err(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "code": code, "message": message}
    out.update(extra)
    return out


# ---------------------------------------------------------------- 缓存根目录

def cache_root(explicit: Optional[str | Path] = None) -> Path:
    """包外缓存根：explicit > 环境变量 > ``<LOCALAPPDATA|home>/光枢/灯具缓存``。

    只解析路径，不建目录——不取件就不该在磁盘上留痕。
    """
    if explicit:
        return Path(explicit)
    env = os.environ.get(ENV_CACHE)
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "光枢" / "灯具缓存"


def _cache_path(root: Path, source: str, sha256: str) -> Path:
    return Path(root) / source / sha256[:2] / f"{sha256}.ies"


def _index_path(root: Path, source: str) -> Path:
    return Path(root) / source / "_index.json"


def _read_index(root: Path, source: str) -> Dict[str, Any]:
    try:
        data = json.loads(_index_path(root, source).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_index(root: Path, source: str, url: str, sha256: str, size: int) -> None:
    data = _read_index(root, source)
    data[url] = {"sha256": sha256, "bytes": size}
    p = _index_path(root, source)
    p.parent.mkdir(parents=True, exist_ok=True)
    part = p.with_suffix(".json.part")
    part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(part, p)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    part.write_bytes(data)
    os.replace(part, path)


# ---------------------------------------------------------------- 魔术头校验

def validate_ies_bytes(raw: bytes) -> Tuple[bool, str]:
    """校验字节是不是一份 IES（LM-63）文件。

    规则：前 2 KB 内含 ``IESNA``/``LM-63`` 或首非空行以 ``IES`` 开头，且全文含
    ``TILT=``；若像 HTML（``<html``/``<!doctype``）或缺 IES 特征即判无效。
    返回 ``(是否有效, 原因)``；原因仅供人看，错误码由调用方统一映射为 ``not_an_ies``。
    """
    if not raw:
        return False, "空内容"
    head = raw[:2048].decode("latin-1", errors="replace")
    full = raw.decode("latin-1", errors="replace")
    lower_head = head.lower()
    lower_full = full.lower()
    if "<html" in lower_full or "<!doctype" in lower_full:
        return False, "HTML 中转页"
    first = next((ln.strip() for ln in head.replace("\r\n", "\n").replace("\r", "\n").split("\n")
                  if ln.strip()), "")
    has_header = ("iesna" in lower_head or "lm-63" in lower_head
                  or first.upper().startswith("IES"))
    has_tilt = "tilt=" in lower_full
    if has_header and has_tilt:
        return True, "ok"
    if not has_header:
        return False, "缺 IESNA/LM-63/IES 头"
    return False, "缺 TILT= 行"


# ---------------------------------------------------------------- HTTP 接缝

def _default_open(request: urllib.request.Request, timeout: float):
    """默认开链：直接 ``urlopen``，继承系统代理环境变量（不屏蔽外网代理）。"""
    return urllib.request.urlopen(request, timeout=timeout)


def _safe_close(resp: Any) -> None:
    close = getattr(resp, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - 关链失败不该盖住主流程
            pass


def _read_limited(resp: Any, limit: int) -> Tuple[bytes, bool]:
    """流式读取，累计超 ``limit`` 立即中止。返回 ``(bytes, 是否超限)``。"""
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            return b"", True
        chunks.append(chunk)
    return b"".join(chunks), False


def _check_url(url: str, allowed_hosts: Any) -> Tuple[bool, str]:
    """只允许 https 且 host 在白名单内。"""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as exc:
        return False, f"URL 无法解析：{exc}"
    if parsed.scheme != "https":
        return False, f"仅允许 https（收到 {parsed.scheme or '空'}）：{url}"
    host = (parsed.hostname or "").lower()
    hosts = {str(h).lower() for h in (allowed_hosts or DEFAULT_ALLOWED_HOSTS)}
    if host not in hosts:
        return False, f"host 不在白名单（{host or '空'}）：{url}"
    return True, "ok"


# ---------------------------------------------------------------- 通用过滤

def _kind_matches(item_kind: Any, wanted_kind: str) -> bool:
    """灯具类型过滤：``point`` 兼容点式、筒灯(downlight)与面板灯(panel)。"""
    w = str(wanted_kind or "").strip().lower()
    if not w:
        return True
    ik = str(item_kind or "").strip().lower()
    if w == "point":
        return ik in {"point", "downlight", "panel"}
    return ik == w


def _match_filters(item: Dict[str, Any], q: str, kind: str, cct_k: Any,
                   max_power_w: Any, min_flux_lm: Any) -> bool:
    """对统一条目做 q/kind/cct_k/max_power_w/min_flux_lm 过滤（None 字段不硬判）。"""
    if q and q.strip():
        ql = q.strip().lower()
        hay = " ".join(str(item.get(k) or "") for k in
                       ("item_id", "model", "lumcat", "manufacturer", "source_url")).lower()
        if ql not in hay:
            return False
    if kind and not _kind_matches(item.get("kind"), kind):
        return False
    if cct_k is not None:
        c = item.get("cct_k")
        if c is None or abs(float(c) - float(cct_k)) > 100:
            return False
    if max_power_w is not None:
        pw = item.get("power_w")
        if pw is not None and float(pw) > float(max_power_w):
            return False
    if min_flux_lm is not None:
        fl = item.get("flux_lm")
        if fl is not None and float(fl) < float(min_flux_lm):
            return False
    return True


# ---------------------------------------------------------------- 抽象基类

class LampSourceAdapter(abc.ABC):
    """灯具检索源适配器：检索出清单、按需取件。"""

    @abc.abstractmethod
    def search(self, **kwargs: Any) -> Dict[str, Any]:
        """按条件检索，返回统一清单结构。"""

    @abc.abstractmethod
    def fetch(self, **kwargs: Any) -> Dict[str, Any]:
        """按 item_id / source_url 取件（可批量 ≤ 3 件）。"""


# ---------------------------------------------------------------- 本地灯库

class LocalAdapter(LampSourceAdapter):
    """用户自带灯库 JSON + 同目录 IES：最合规、最不易失效的一档。"""

    def __init__(self, library_path: Optional[str | Path] = None) -> None:
        self.library_path = library_path

    def _row_flux(self, row: Dict[str, Any]) -> Tuple[Optional[float], Optional[str]]:
        raw = row.get("flux_lm")
        photo = row.get("flux_lm_photometric")
        if raw is not None:
            return raw, "catalog"
        if photo is not None:
            return photo, "ies_integrated"
        return None, None

    def _row_to_item(self, row: Dict[str, Any]) -> Dict[str, Any]:
        item = _blank_item()
        sku = row.get("sku")
        ies_path = row.get("ies_path")
        sha: Optional[str] = None
        size: Optional[int] = None
        ies_ok = False
        exists = bool(ies_path) and Path(str(ies_path)).is_file()
        if exists:
            try:
                data = Path(str(ies_path)).read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                size = len(data)
                ies_ok = row.get("ies_status") == "ok"
            except OSError:
                exists = False
        flux, fsrc = self._row_flux(row)
        size_m = row.get("size_m")
        dim_mm = ([round(float(v) * 1000.0, 1) for v in size_m]
                  if isinstance(size_m, (list, tuple)) and size_m else None)
        item.update({
            "item_id": f"local:{sku}" if sku else None,
            "source": "local",
            "source_url": row.get("source_url"),
            "fetched_at": row.get("fetched_at"),
            "manufacturer": row.get("manufacturer"),
            "model": row.get("model"),
            "lumcat": row.get("lumcat") or row.get("lum_cat"),
            "kind": row.get("kind"),
            "power_w": row.get("power_w"),
            "flux_lm": flux,
            "flux_source": fsrc,
            "cct_k": row.get("cct_k"),
            "dim_mm": dim_mm,
            "ies_path": str(ies_path) if exists else None,
            "ies_sha256": sha,
            "ies_bytes": size,
            "ies_ok": ies_ok,
            "note": None if ies_ok else "ies_missing",
            "license_note": row.get("license_note"),
            "ies_file": row.get("ies_file"),
            "download_url": row.get("download_url"),
        })
        return item

    def search(self, q: str = "", kind: str = "", cct_k: Any = None,
               max_power_w: Any = None, min_flux_lm: Any = None,
               limit: Any = 20, **kwargs: Any) -> Dict[str, Any]:
        lib, status = load_lamp_library(explicit=self.library_path)
        if lib is None:
            return _err("library_unavailable", status)
        rows = lib["items"]
        total_raw = len(rows)
        matched: List[Dict[str, Any]] = []
        for row in rows:
            if q and q.strip():
                ql = q.strip().lower()
                fields = (row.get("sku"), row.get("model"), row.get("name"),
                          row.get("manufacturer"), row.get("lumcat"), row.get("lum_cat"))
                if not any(v and ql in str(v).lower() for v in fields):
                    continue
            if kind and not _kind_matches(row.get("kind"), kind):
                continue
            if cct_k is not None:
                c = row.get("cct_k")
                if c is None or abs(float(c) - float(cct_k)) > 100:
                    continue
            if max_power_w is not None:
                pw = row.get("power_w")
                if pw is not None and float(pw) > float(max_power_w):
                    continue
            if min_flux_lm is not None:
                fl, _ = self._row_flux(row)
                if fl is not None and float(fl) < float(min_flux_lm):
                    continue
            matched.append(row)
        if cct_k is not None:
            matched.sort(key=lambda r: abs(float(r.get("cct_k") or 0) - float(cct_k)))
        total = len(matched)
        sliced = matched[:_clamp_limit(limit)]
        if not sliced:
            return {"ok": True, "source": "local", "code": "no_match",
                    "total_raw": total_raw, "total": 0, "count": 0, "items": []}
        items = [self._row_to_item(r) for r in sliced]
        return {"ok": True, "source": "local", "code": "ok", "total_raw": total_raw,
                "total": total, "count": len(items), "items": items}

    def fetch(self, item_id: Optional[str] = None, source_url: Optional[str] = None,
              items: Optional[List[Any]] = None, cache_dir: Any = None,
              allowed_hosts: Any = None, **kwargs: Any) -> Dict[str, Any]:
        if items is not None:
            return _batch_fetch(self, items, cache_dir, allowed_hosts)
        sku = None
        if item_id and str(item_id).startswith("local:"):
            sku = str(item_id).split(":", 1)[1]
        if not sku:
            return _err("ies_missing", "local 取件需要 item_id=local:<sku>")
        lib, status = load_lamp_library(explicit=self.library_path)
        if lib is None:
            return _err("library_unavailable", status)
        row = lib["index"].get(sku)
        if row is None:
            return _err("no_match", f"灯库没有 {sku}")
        item = self._row_to_item(row)
        if not item["ies_ok"]:
            return _err("ies_missing", f"{sku} 没有可用 IES 文件")
        return {"ok": True, **item}


# ---------------------------------------------------------------- 共享取件核

def _resolve_item_id(item_id: Optional[str], url: str, source: str, sha256: str) -> str:
    if item_id:
        return str(item_id)
    if source == "ieslibrary":
        m = re.search(r"/ies/([0-9A-Za-z]+)/?$", url)
        if m:
            return f"ieslib:{m.group(1)}"
    return f"{source}:{sha256[:16]}"


def _success_from_path(path: Path, url: str, source: str, sha256: str,
                       size: int, item_id: Optional[str]) -> Dict[str, Any]:
    try:
        ph = parse_ies(path)
    except IesParseError as exc:
        return _err("not_an_ies", f"IES 解析失败：{exc}", source_url=url)
    item = _blank_item()
    item.update({
        "item_id": _resolve_item_id(item_id, url, source, sha256),
        "source": source,
        "source_url": url,
        "fetched_at": _now(),
        "manufacturer": ph.manufacturer or None,
        "model": ph.luminaire or None,
        "lumcat": ph.lum_cat or None,
        "power_w": ph.input_watts,
        "flux_lm": ph.lumens,
        "flux_source": "ies_integrated",
        "ies_path": str(path),
        "ies_sha256": sha256,
        "ies_bytes": size,
        "ies_ok": True,
        "note": None,
        "download_url": url,
    })
    return {"ok": True, **item}


_CHASH_RE = re.compile(
    r"""href=["']((?:https://ieslibrary\.com)?/browse/download/ies/[0-9A-Za-z]+/[0-9A-Za-z]+\?cHash=[0-9A-Za-z]+)["']"""
)


def _download_bytes(url: str, opener: Callable[..., Any], timeout: float,
                    referer: Optional[str] = None) -> Tuple[Optional[bytes], Optional[Dict[str, Any]]]:
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    try:
        resp = opener(request, timeout=timeout)
        try:
            data, exceeded = _read_limited(resp, MAX_FETCH_BYTES)
        finally:
            _safe_close(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return None, _err("ies_missing", f"{url} 文件缺失（HTTP {exc.code}）", source_url=url)
        return None, _err("source_unreachable", f"下载 {url} 失败：HTTP {exc.code}", source_url=url)
    except urllib.error.URLError as exc:
        return None, _err("source_unreachable", f"连不上 {url}：{exc.reason}", source_url=url)
    except (TimeoutError, OSError) as exc:
        return None, _err("source_unreachable", f"下载 {url} 出错：{exc}", source_url=url)
    if exceeded:
        return None, _err("fetch_budget_exceeded", f"响应超过 {MAX_FETCH_BYTES} 字节上限，已中止", source_url=url)
    return data, None


def _post_json(url: str, payload: Dict[str, Any], opener: Callable[..., Any],
               timeout: float, extra_headers: Optional[Dict[str, str]] = None) -> Tuple[Any, Optional[Dict[str, Any]]]:
    headers = {"Content-Type": "application/json", "User-Agent": _USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers=headers)
    try:
        resp = opener(req, timeout=timeout)
        try:
            raw = resp.read()
        finally:
            _safe_close(resp)
    except urllib.error.HTTPError as exc:
        return None, _err("source_unreachable", f"检索失败：HTTP {exc.code}")
    except urllib.error.URLError as exc:
        return None, _err("source_unreachable", f"连不上源：{exc.reason}")
    except (TimeoutError, OSError) as exc:
        return None, _err("source_unreachable", f"检索出错：{exc}")
    try:
        return json.loads(raw), None
    except ValueError as exc:
        return None, _err("source_unreachable", f"检索返回非 JSON：{exc}")


def _extract_chash_url(raw: bytes, base_url: str) -> Optional[str]:
    m = _CHASH_RE.search(raw[:65536].decode("utf-8", errors="replace"))
    return urllib.parse.urljoin(base_url, _html.unescape(m.group(1))) if m else None


def _batch_fetch(adapter: LampSourceAdapter, items: Any, cache_dir: Any, allowed_hosts: Any,
                 str_field: str = "item_id") -> Dict[str, Any]:
    if not isinstance(items, list) or len(items) > MAX_FETCH_COUNT:
        return _err("fetch_budget_exceeded", f"单次最多取 {MAX_FETCH_COUNT} 件")
    out = []
    for it in items:
        kw = ({"item_id": it.get("item_id"), "source_url": it.get("source_url")}
              if isinstance(it, dict) else {str_field: it})
        out.append(adapter.fetch(cache_dir=cache_dir, allowed_hosts=allowed_hosts, **kw))
    return {"ok": True, "count": len(out), "items": out}


def _fetch_url_to_cache(url: str, *, source: str, cache_dir: Any, allowed_hosts: Any,
                        opener: Callable[..., Any], timeout: float,
                        item_id: Optional[str] = None) -> Dict[str, Any]:
    """下载 → 两跳 cHash 解析 → 白名单/预算/魔术头校验 → 内容寻址缓存 → 解析。"""
    ok, why = _check_url(url, allowed_hosts)
    if not ok:
        return _err("blocked_by_allowlist", why, source_url=url)

    root = cache_root(cache_dir)
    cached = _read_index(root, source).get(url)
    if isinstance(cached, dict) and cached.get("sha256"):
        p = _cache_path(root, source, cached["sha256"])
        if p.is_file() and p.stat().st_size > 0:
            return _success_from_path(p, url, source, cached["sha256"],
                                      p.stat().st_size, item_id)

    data, err_resp = _download_bytes(url, opener, timeout)
    if err_resp is not None or data is None:
        return err_resp or _err("source_unreachable", "下载失败", source_url=url)

    valid, detail = validate_ies_bytes(data)
    if not valid and source == "ieslibrary":
        hop2 = _extract_chash_url(data, url)
        if hop2:
            ok2, why2 = _check_url(hop2, allowed_hosts)
            if not ok2:
                return _err("blocked_by_allowlist", why2, source_url=hop2)
            data, err2 = _download_bytes(hop2, opener, timeout, referer=url)
            if err2 is not None or data is None:
                return err2 or _err("source_unreachable", "两跳下载失败", source_url=hop2)
            valid, detail = validate_ies_bytes(data)
    if not valid:
        return _err("not_an_ies", f"取回内容不是 IES（{detail}）", source_url=url)

    sha256 = hashlib.sha256(data).hexdigest()
    size = len(data)
    p = _cache_path(root, source, sha256)
    if not (p.is_file() and p.stat().st_size > 0):
        _atomic_write(p, data)
    _write_index(root, source, url, sha256, size)
    return _success_from_path(p, url, source, sha256, size, item_id)


# ---------------------------------------------------------------- ieslibrary

class IesLibraryAdapter(LampSourceAdapter):
    """公共聚合库：只读检索 + 按需取件，受白名单与预算限制。"""

    def __init__(self, opener: Optional[Callable[..., Any]] = None,
                 allowed_hosts: Optional[Any] = None, cache_dir: Any = None,
                 timeout: float = _DEFAULT_TIMEOUT) -> None:
        self.opener = opener or _default_open
        self.allowed_hosts = set(allowed_hosts) if allowed_hosts else set(DEFAULT_ALLOWED_HOSTS)
        self.cache_dir = cache_dir
        self.timeout = timeout

    def _entry_to_item(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        item = _blank_item()
        hash_str = str(entry.get("hash") or entry.get("hashStr") or entry.get("id") or "")
        dl = str(entry.get("downloadUrlIes") or "")
        source_url: Optional[str] = None
        if dl.startswith("/"):
            source_url = _IESLIB_BASE + dl
        elif dl.startswith("https://"):
            source_url = dl
        ies_ok = bool(entry.get("hasIes"))
        item.update({
            "item_id": f"ieslib:{hash_str}" if hash_str else None,
            "source": "ieslibrary",
            "source_url": source_url,
            "manufacturer": (entry.get("manufacturString") or entry.get("manufactur")
                             or entry.get("manufacturer")),
            "model": entry.get("luminaire"),
            "lumcat": entry.get("lumcat"),
            "power_w": None,          # 严禁把目录页 energy 当功率
            "flux_lm": None,
            "flux_source": "pending_fetch",
            "ies_ok": ies_ok,
            "note": None if ies_ok else "ies_missing",
            "download_url": source_url,
        })
        return item

    def search(self, q: str = "", kind: str = "", cct_k: Any = None,
               max_power_w: Any = None, min_flux_lm: Any = None,
               limit: Any = 20, **kwargs: Any) -> Dict[str, Any]:
        ok, why = _check_url(_IESLIB_SEARCH_URL, self.allowed_hosts)
        if not ok:
            return _err("blocked_by_allowlist", why)
        doc, err_resp = _post_json(_IESLIB_SEARCH_URL, {"page": 1, "pageSize": 24, "manufactur": ""},
                                   self.opener, self.timeout)
        if err_resp is not None:
            return err_resp

        if isinstance(doc, list):
            raw_list = doc
        elif isinstance(doc, dict):
            raw_list = next((doc[k] for k in ("data", "rows", "list", "items", "records")
                             if isinstance(doc.get(k), list)), [])
        else:
            raw_list = []
        total_raw = len(raw_list)
        candidates = [self._entry_to_item(e) for e in raw_list if isinstance(e, dict)]
        filtered = [it for it in candidates
                    if _match_filters(it, q, kind, cct_k, max_power_w, min_flux_lm)]
        total = len(filtered)
        sliced = filtered[:_clamp_limit(limit)]
        if not sliced:
            return {"ok": True, "source": "ieslibrary", "code": "no_match",
                    "total_raw": total_raw, "total": 0, "count": 0, "items": []}
        return {"ok": True, "source": "ieslibrary", "code": "ok", "total_raw": total_raw,
                "total": total, "count": len(sliced), "items": sliced}

    def fetch(self, item_id: Optional[str] = None, source_url: Optional[str] = None,
              items: Optional[List[Any]] = None, cache_dir: Any = None,
              allowed_hosts: Any = None, **kwargs: Any) -> Dict[str, Any]:
        if items is not None:
            return _batch_fetch(self, items, cache_dir, allowed_hosts)

        hosts = allowed_hosts or self.allowed_hosts
        if source_url:
            url = source_url
        elif item_id and str(item_id).startswith("ieslib:"):
            h = str(item_id).split(":", 1)[1]
            url = f"{_IESLIB_BASE}/browse/download/ies/{h}"
        elif item_id:
            return _err("ies_missing", f"无法解析 item_id：{item_id}")
        else:
            return _err("ies_missing", "需要 item_id 或 source_url")
        return _fetch_url_to_cache(url, source="ieslibrary",
                                   cache_dir=cache_dir or self.cache_dir,
                                   allowed_hosts=hosts, opener=self.opener,
                                   timeout=self.timeout, item_id=item_id)


# ---------------------------------------------------------------- Exa（P1 预留）

class ExaWebAdapter(LampSourceAdapter):
    """Exa 网页检索源（P1 扩展点）：只取候选链接，取件走同一套闸。"""

    def __init__(self, api_key: Optional[str] = None,
                 opener: Optional[Callable[..., Any]] = None,
                 allowed_hosts: Optional[Any] = None, cache_dir: Any = None,
                 timeout: float = _DEFAULT_TIMEOUT) -> None:
        self.api_key = api_key or os.environ.get("EXA_API_KEY")
        self.opener = opener or _default_open
        self.allowed_hosts = set(allowed_hosts) if allowed_hosts else set(DEFAULT_ALLOWED_HOSTS)
        self.cache_dir = cache_dir
        self.timeout = timeout

    @staticmethod
    def _unconfigured() -> Dict[str, Any]:
        return _err("source_unconfigured", "未配置 EXA_API_KEY，暂不启用 Exa 检索源")

    def search(self, q: str = "", kind: str = "", cct_k: Any = None,
               max_power_w: Any = None, min_flux_lm: Any = None,
               limit: Any = 20, **kwargs: Any) -> Dict[str, Any]:
        if not self.api_key:
            return self._unconfigured()
        doc, err_resp = _post_json(_EXA_SEARCH_URL, {"query": q or "IES photometric file",
                                                    "numResults": _clamp_limit(limit)},
                                   self.opener, self.timeout,
                                   extra_headers={"x-api-key": str(self.api_key)})
        if err_resp is not None:
            return err_resp

        results = doc.get("results") if isinstance(doc, dict) else []
        results = results if isinstance(results, list) else []
        items: List[Dict[str, Any]] = []
        for r in results:
            if not isinstance(r, dict) or not r.get("url"):
                continue
            item = _blank_item()
            item.update({
                "source": "exa",
                "source_url": r.get("url"),
                "model": r.get("title"),
                "power_w": None,          # 禁止采信网页文案功率/光通量
                "flux_lm": None,
                "flux_source": None,
                "ies_ok": False,
                "note": "pending_fetch",
                "download_url": r.get("url"),
            })
            items.append(item)
        sliced = items[:_clamp_limit(limit)]
        if not sliced:
            return {"ok": True, "source": "exa", "code": "no_match",
                    "total_raw": len(results), "total": 0, "count": 0, "items": []}
        return {"ok": True, "source": "exa", "code": "ok", "total_raw": len(results),
                "total": len(items), "count": len(sliced), "items": sliced}

    def fetch(self, item_id: Optional[str] = None, source_url: Optional[str] = None,
              items: Optional[List[Any]] = None, cache_dir: Any = None,
              allowed_hosts: Any = None, **kwargs: Any) -> Dict[str, Any]:
        if not self.api_key:
            return self._unconfigured()
        if items is not None:
            return _batch_fetch(self, items, cache_dir, allowed_hosts, str_field="source_url")
        hosts = allowed_hosts or self.allowed_hosts
        if not source_url:
            return _err("blocked_by_allowlist", "Exa 取件需要 source_url")
        return _fetch_url_to_cache(source_url, source="exa",
                                   cache_dir=cache_dir or self.cache_dir,
                                   allowed_hosts=hosts, opener=self.opener,
                                   timeout=self.timeout, item_id=item_id)


# ---------------------------------------------------------------- 顶层入口

def _make_adapter(source: str, opener: Any, allowed_hosts: Any, cache_dir: Any,
                  kwargs: Dict[str, Any]) -> Optional[LampSourceAdapter]:
    if source == "local":
        return LocalAdapter(library_path=kwargs.get("library_path") or kwargs.get("library"))
    if source == "ieslibrary":
        return IesLibraryAdapter(opener=opener, allowed_hosts=allowed_hosts,
                                 cache_dir=cache_dir, timeout=kwargs.get("timeout", _DEFAULT_TIMEOUT))
    if source == "exa":
        return ExaWebAdapter(api_key=kwargs.get("api_key"), opener=opener,
                             allowed_hosts=allowed_hosts, cache_dir=cache_dir,
                             timeout=kwargs.get("timeout", _DEFAULT_TIMEOUT))
    return None


def search_lamps(source: str = "local", q: str = "", kind: str = "",
                 cct_k: Any = None, max_power_w: Any = None, min_flux_lm: Any = None,
                 limit: Any = 20, **kwargs: Any) -> Dict[str, Any]:
    """顶层检索入口，供壳层与单测直接调用。"""
    src = (source or "local").lower()
    adapter = _make_adapter(src, kwargs.get("opener"), kwargs.get("allowed_hosts"),
                            kwargs.get("cache_dir"), kwargs)
    if adapter is None:
        return _err("unknown_source", f"未知检索源：{source}")
    return adapter.search(q=q, kind=kind, cct_k=cct_k, max_power_w=max_power_w, min_flux_lm=min_flux_lm, limit=limit, **kwargs)


def fetch_lamps(item_id: Optional[str] = None, source_url: Optional[str] = None,
                items: Optional[List[Any]] = None, cache_dir: Any = None,
                allowed_hosts: Any = None, **kwargs: Any) -> Dict[str, Any]:
    """顶层取件入口：单件返回扁平回执，多件返回 ``{ok, count, items}``。"""
    opener = kwargs.get("opener")
    source = (kwargs.get("source") or "ieslibrary").lower()
    if items is not None:
        if not isinstance(items, list) or len(items) > MAX_FETCH_COUNT:
            return _err("fetch_budget_exceeded", f"单次最多取 {MAX_FETCH_COUNT} 件")
    else:
        if item_id and str(item_id).startswith("local:"):
            source = "local"
        elif item_id and str(item_id).startswith("ieslib:"):
            source = "ieslibrary"

    adapter = _make_adapter(source, opener, allowed_hosts, cache_dir, kwargs)
    if adapter is None:
        return _err("unknown_source", f"未知检索源：{source}")

    if items is None:
        return adapter.fetch(item_id=item_id, source_url=source_url, cache_dir=cache_dir, allowed_hosts=allowed_hosts)

    out: List[Dict[str, Any]] = []
    total_bytes = 0
    for it in items:
        if isinstance(it, dict):
            res = adapter.fetch(item_id=it.get("item_id"), source_url=it.get("source_url"),
                                cache_dir=cache_dir, allowed_hosts=allowed_hosts)
        else:
            res = adapter.fetch(item_id=it, cache_dir=cache_dir, allowed_hosts=allowed_hosts)
        out.append(res)
        if isinstance(res, dict) and res.get("ok") and isinstance(res.get("ies_bytes"), int):
            total_bytes += res["ies_bytes"]
    if total_bytes > MAX_FETCH_BYTES:
        return _err("fetch_budget_exceeded",
                    f"本批总字节 {total_bytes} 超过 {MAX_FETCH_BYTES} 上限")
    return {"ok": True, "count": len(out), "items": out}


def verify_gateway_item(item_id: Optional[str] = None, ies_path: Optional[str] = None,
                        ies_sha256: Optional[str] = None, cache_dir: Any = None) -> Dict[str, Any]:
    """按 item_id 查缓存，或直接按 ies_path 算 SHA-256 与记录比对。"""
    root = cache_root(cache_dir)
    target: Optional[Path] = None
    if ies_path:
        p = Path(str(ies_path))
        if not p.is_file():
            return _err("ies_missing", f"文件不存在：{ies_path}")
        target = p
    elif item_id:
        if str(item_id).startswith("ieslib:"):
            h = str(item_id).split(":", 1)[1]
            url = f"{_IESLIB_BASE}/browse/download/ies/{h}"
            rec = _read_index(root, "ieslibrary").get(url)
            if not isinstance(rec, dict) or not rec.get("sha256"):
                return _err("ies_missing", f"缓存中没有 {item_id}")
            p = _cache_path(root, "ieslibrary", rec["sha256"])
            if not (p.is_file() and p.stat().st_size > 0):
                return _err("ies_missing", f"缓存文件缺失：{p}")
            target = p
        else:
            return _err("ies_missing", f"无法解析 item_id：{item_id}")
    else:
        return _err("ies_missing", "需要 item_id 或 ies_path")

    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    size = target.stat().st_size
    if ies_sha256 and actual != ies_sha256:
        return _err("fingerprint_mismatch", "SHA-256 与记录不符",
                    ies_sha256=actual, ies_path=str(target))
    return {"ok": True, "item_id": item_id, "ies_path": str(target), "ies_sha256": actual, "ies_bytes": size, "ies_ok": True}
