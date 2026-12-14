# -*- coding: utf-8 -*-
"""在线灯具网关 P0 全量判据单测（全离线 mock 网络，不强依赖真外网）。

逐条对应 ``D:\\光枢\\Magpie\\cases_P0_source_adapters.json``：
本地三条真实 NVC 的 sha/bytes/flux、无命中、ieslibrary 24 条与 energy≠功率、
同 id 两次取件命中缓存、HTML 拦截、白名单、预算、三错误码独立、指纹校验、Exa 未配置/配置。
"""
from __future__ import annotations

import hashlib
import json
import urllib.error

import pytest

from optiflow.lampgate import (
    DEFAULT_ALLOWED_HOSTS,
    MAX_FETCH_BYTES,
    ExaWebAdapter,
    IesLibraryAdapter,
    LocalAdapter,
    cache_root,
    fetch_lamps,
    search_lamps,
    validate_ies_bytes,
    verify_gateway_item,
)


# ---------------------------------------------------------------- 测试替身

class FakeResponse:
    """最小 urlopen 响应替身：支持 read(n) / close / 上下文管理器。"""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self._pos = 0
        self.status = status

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            data = self._body[self._pos:]
            self._pos = len(self._body)
            return data
        data = self._body[self._pos:self._pos + n]
        self._pos += len(data)
        return data

    def close(self) -> None:
        pass

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class HugeResponse:
    """懒生成超大响应，避免测试里真占 10 MB 内存。"""

    def __init__(self, total: int) -> None:
        self.remaining = total
        self.status = 200

    def read(self, n: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        take = min(n if n and n > 0 else 65536, self.remaining, 1024 * 1024)
        self.remaining -= take
        return b"A" * take

    def close(self) -> None:
        pass


class FakeOpener:
    """把 url 映射到响应/异常的可注入 opener，记录被调用的 url。"""

    def __init__(self, routes) -> None:
        self.routes = routes
        self.calls = []

    def __call__(self, request, timeout=None):
        url = getattr(request, "full_url", request)
        self.calls.append(url)
        for pred, handler in self.routes:
            if pred(url):
                return handler(request)
        raise AssertionError(f"unexpected url: {url}")


def _valid_ies(manufacturer: str = "TestCo", watts: float = 10.0) -> bytes:
    return (
        "IESNA:LM-63-2002\n"
        f"[MANUFAC] {manufacturer}\n"
        "TILT=NONE\n"
        "1 -1 1 5 1 1 2 0 0 0\n"
        f"1 1 {watts}\n"
        "0 10 20 30 40\n"
        "0\n"
        "1000 1000 1000 500 100\n"
    ).encode("utf-8")


def _fake_ieslib_entry(idx: int, has_ies: bool = True) -> dict:
    h = f"{idx:032x}"
    return {
        "hash": h,
        "luminaire": f"LUMINAIRE-{idx}",
        "lumcat": f"CAT-{idx}",
        "manufacturString": "ACME LIGHTING",
        "manUid": 2,
        "hasIes": has_ies,
        "hasLdt": False,
        "downloadUrlIes": f"/browse/download/ies/{h}" if has_ies else "",
        "downloadCount": 100 + idx,
        "energy": 0.00276,
    }


# ---------------------------------------------------------------- 1. 本地三条真实 NVC

def test_local_matches_three_real_nvc_models():
    adapter = LocalAdapter()
    expect = {
        "nvc_NLI4961_15w_4000k": {
            "item_id": "local:nvc_nli4961_15w_4000k",
            "sha": "652a15f3d774ed7579d3338d30269a5781e56d67643b085146e6b12e402c40b3",
            "bytes": 74230, "flux": 967.0, "power": 15.0, "cct": 4000,
        },
        "nvc_NLI4961_15w_6500k": {
            "item_id": "local:nvc_nli4961_15w_6500k",
            "sha": "38bf150985cf4f4ff1291f5b43ff767b0cbe1c3283fe253e1ee7d3bd690a9752",
            "bytes": 73472, "flux": 1107.5, "power": 15.0, "cct": 6500,
        },
        "nvc_NLI4962_30w_4000k": {
            "item_id": "local:nvc_nli4962_30w_4000k",
            "sha": "4175070281ae9d85320c06e120f88dc1ea5fb041fc09bffb18246fd84333cec8",
            "bytes": 71113, "flux": 1954.1, "power": 30.0, "cct": 4000,
        },
    }
    for q, exp in expect.items():
        res = adapter.search(q=q)
        assert res["ok"] is True and res["code"] == "ok"
        assert res["count"] == 1
        it = res["items"][0]
        assert it["item_id"] == exp["item_id"]
        assert it["ies_sha256"] == exp["sha"]
        assert it["ies_bytes"] == exp["bytes"]
        assert it["flux_lm"] == exp["flux"]
        assert it["flux_source"] == "ies_integrated"
        assert it["power_w"] == exp["power"]
        assert it["cct_k"] == exp["cct"]
        assert it["kind"] == "linear"
        assert it["manufacturer"] == "NVC"
        assert it["ies_ok"] is True
        assert it["note"] is None

    # 夹具里的第一条还核对了 ies_file 名
    first = adapter.search(q="nvc_NLI4961_15w_4000k")["items"][0]
    assert first["ies_file"] == "nvc_nli4961_15w_4000k.ies"
    assert first["model"] == "nvc_NLI4961_15w_4000k"


# ---------------------------------------------------------------- 2. 无命中

def test_local_nonexistent_returns_no_match():
    res = LocalAdapter().search(q="完全不存在的型号XYZ")
    assert res["ok"] is True
    assert res["code"] == "no_match"
    assert res["count"] == 0
    assert res["items"] == []


# ---------------------------------------------------------------- 3. ieslibrary 24 条

def test_ieslibrary_search_24_raw_limit_and_energy_not_power():
    entries = [_fake_ieslib_entry(i, has_ies=(i != 0)) for i in range(24)]
    opener = FakeOpener([
        (lambda u: "pageIes" in u, lambda req: FakeResponse(json.dumps(entries).encode())),
    ])
    adapter = IesLibraryAdapter(opener=opener)

    res = adapter.search(limit=2)
    assert res["ok"] is True
    assert res["total_raw"] == 24            # 服务端忽略 pageSize，恒 24
    assert res["count"] == 2                 # limit 本地切片
    assert len(res["items"]) == 2

    # energy 绝不能被当成功率；未取件前功率/光通量都空
    for it in res["items"]:
        assert it["power_w"] is None
        assert it["flux_lm"] is None
        assert it["flux_source"] == "pending_fetch"

    # hasIes=False 的条目仍要留在清单里，并写明 ies_missing
    allres = adapter.search(limit=24)
    assert allres["count"] == 24
    missing = [it for it in allres["items"] if not it["ies_ok"]]
    assert len(missing) == 1
    assert missing[0]["note"] == "ies_missing"
    assert missing[0]["item_id"] == f"ieslib:{0:032x}"
    assert all(it["power_w"] is None for it in allres["items"])

    # source_url 拼接与 item_id 形态
    ok_item = allres["items"][1]
    assert ok_item["item_id"] == f"ieslib:{1:032x}"
    assert ok_item["source_url"] == f"https://ieslibrary.com/browse/download/ies/{1:032x}"


# ---------------------------------------------------------------- 4. 同 id 两次命中缓存

def test_fetch_twice_same_sha_and_cache_hit(tmp_path):
    body = _valid_ies()
    sha = hashlib.sha256(body).hexdigest()
    downloads = {"n": 0}

    def download(req):
        downloads["n"] += 1
        return FakeResponse(body)

    opener = FakeOpener([(lambda u: True, download)])
    adapter = IesLibraryAdapter(opener=opener)
    cache = tmp_path / "cache"
    iid = "ieslib:abcdef0123456789abcdef0123456789"

    r1 = adapter.fetch(item_id=iid, cache_dir=str(cache))
    assert r1["ok"] is True and r1["ies_ok"] is True
    assert r1["ies_sha256"] == sha
    assert r1["ies_bytes"] == len(body)

    r2 = adapter.fetch(item_id=iid, cache_dir=str(cache))
    assert r2["ies_sha256"] == sha
    assert downloads["n"] == 1, "第二次应命中内容寻址缓存，不重复下载"

    expected = cache / "ieslibrary" / sha[:2] / f"{sha}.ies"
    assert expected.is_file()
    assert r1["ies_path"] == str(expected)


# ---------------------------------------------------------------- 5. HTML 拦截 + 零新增

def test_html_response_is_not_an_ies_and_writes_nothing(tmp_path):
    html = b"<html><head><title>redirect</title></head><body>...</body></html>"
    opener = FakeOpener([(lambda u: True, lambda req: FakeResponse(html))])
    adapter = IesLibraryAdapter(opener=opener)
    cache = tmp_path / "cache"

    res = adapter.fetch(item_id="ieslib:" + "d" * 32, cache_dir=str(cache))
    assert res["ok"] is False
    assert res["code"] == "not_an_ies"

    files = [p for p in cache.rglob("*") if p.is_file()] if cache.exists() else []
    assert files == [], "非 IES 内容绝不写入缓存"


# ---------------------------------------------------------------- 6. 白名单

def test_blocked_by_allowlist(tmp_path):
    opener = FakeOpener([(lambda u: True, lambda req: FakeResponse(_valid_ies()))])
    adapter = IesLibraryAdapter(opener=opener)

    r1 = adapter.fetch(source_url="https://evil.example.com/x.ies", cache_dir=str(tmp_path / "a"))
    assert r1["ok"] is False and r1["code"] == "blocked_by_allowlist"

    r2 = adapter.fetch(source_url="http://ieslibrary.com/x.ies", cache_dir=str(tmp_path / "b"))
    assert r2["ok"] is False and r2["code"] == "blocked_by_allowlist"

    assert opener.calls == [], "越界/非 https 不应发起下载"


# ---------------------------------------------------------------- 7. 预算

def test_budget_exceeded_count_and_bytes(tmp_path):
    # 4 件 > MAX_FETCH_COUNT → 取件预算超限
    four = [{"item_id": f"ieslib:{i:032x}"} for i in range(4)]
    r = fetch_lamps(items=four, cache_dir=str(tmp_path / "c"))
    assert r["ok"] is False and r["code"] == "fetch_budget_exceeded"

    # 流式响应超 10 MB + 1 B → 立即中止
    huge = HugeResponse(MAX_FETCH_BYTES + 1)
    opener = FakeOpener([(lambda u: True, lambda req: huge)])
    adapter = IesLibraryAdapter(opener=opener)
    r2 = adapter.fetch(item_id="ieslib:" + "e" * 32, cache_dir=str(tmp_path / "c2"))
    assert r2["ok"] is False and r2["code"] == "fetch_budget_exceeded"

    # 超预算不得写缓存
    files = ([p for p in (tmp_path / "c2").rglob("*") if p.is_file()]
             if (tmp_path / "c2").exists() else [])
    assert files == []


# ---------------------------------------------------------------- 8. 三错误码独立

def test_error_codes_are_distinct(tmp_path):
    # 断网 URLError → source_unreachable
    def boom(req):
        raise urllib.error.URLError("dns fail")

    a1 = IesLibraryAdapter(opener=FakeOpener([(lambda u: True, boom)]))
    r1 = a1.fetch(item_id="ieslib:" + "b" * 32, cache_dir=str(tmp_path / "a"))
    assert r1["code"] == "source_unreachable"

    # 改 host → blocked_by_allowlist
    a2 = IesLibraryAdapter(opener=FakeOpener([]))
    r2 = a2.fetch(source_url="https://evil.example.com/x.ies", cache_dir=str(tmp_path / "b"))
    assert r2["code"] == "blocked_by_allowlist"

    # 文件缺失 404 → ies_missing
    def notfound(req):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    a3 = IesLibraryAdapter(opener=FakeOpener([(lambda u: True, notfound)]))
    r3 = a3.fetch(item_id="ieslib:" + "c" * 32, cache_dir=str(tmp_path / "d"))
    assert r3["code"] == "ies_missing"

    assert len({r1["code"], r2["code"], r3["code"]}) == 3


# ---------------------------------------------------------------- 9. 指纹校验

def test_verify_gateway_item_fingerprint_mismatch(tmp_path):
    p = tmp_path / "x.ies"
    body = _valid_ies()
    p.write_bytes(body)
    sha = hashlib.sha256(body).hexdigest()

    ok = verify_gateway_item(ies_path=str(p), ies_sha256=sha)
    assert ok["ok"] is True and ok["ies_sha256"] == sha

    tampered = bytearray(body)
    tampered[0] ^= 0xFF
    p.write_bytes(bytes(tampered))
    bad = verify_gateway_item(ies_path=str(p), ies_sha256=sha)
    assert bad["ok"] is False and bad["code"] == "fingerprint_mismatch"

    # 缺件 → ies_missing
    missing = verify_gateway_item(ies_path=str(tmp_path / "nope.ies"), ies_sha256=sha)
    assert missing["ok"] is False and missing["code"] == "ies_missing"


# ---------------------------------------------------------------- 10. Exa 预留

def test_exa_unconfigured(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    adapter = ExaWebAdapter()
    assert adapter.search(q="x")["code"] == "source_unconfigured"
    assert adapter.fetch(source_url="https://ieslibrary.com/x.ies")["code"] == "source_unconfigured"


def test_exa_configured_search_then_html_blocked(tmp_path):
    cand = "https://ieslibrary.com/browse/download/ies/" + "f" * 32
    search_doc = {"results": [{"url": cand, "title": "Candidate IES"}]}

    def handler(req):
        if "api.exa.ai/search" in req.full_url:
            return FakeResponse(json.dumps(search_doc).encode())
        return FakeResponse(b"<html>not an ies</html>")

    opener = FakeOpener([(lambda u: True, handler)])
    adapter = ExaWebAdapter(api_key="test-key", opener=opener)

    res = adapter.search(q="IES files for NVC")
    assert res["ok"] is True and res["count"] == 1
    item = res["items"][0]
    assert item["source"] == "exa"
    assert item["source_url"] == cand
    assert item["power_w"] is None and item["flux_lm"] is None  # 不采信网页文案

    # 取件走同一 not_an_ies 闸
    f = adapter.fetch(source_url=cand, cache_dir=str(tmp_path / "c"))
    assert f["ok"] is False and f["code"] == "not_an_ies"

    # 同一白名单闸：越界 host 被拦
    blocked = adapter.fetch(source_url="https://evil.example.com/x.ies",
                            cache_dir=str(tmp_path / "c"))
    assert blocked["code"] == "blocked_by_allowlist"


# ---------------------------------------------------------------- 辅助判据

def test_validate_ies_bytes_magic():
    assert validate_ies_bytes(_valid_ies())[0] is True
    assert validate_ies_bytes(b"<html><body>x</body></html>")[0] is False
    assert validate_ies_bytes(b"<!doctype html><html></html>")[0] is False
    assert validate_ies_bytes(b"hello world")[0] is False
    # 有 IES 头但缺 TILT=
    assert validate_ies_bytes(b"IESNA:LM-63-2002\n[MANUFAC] X\n")[0] is False


def test_cache_root_priority(monkeypatch, tmp_path):
    explicit = tmp_path / "explicit"
    assert cache_root(str(explicit)) == explicit
    monkeypatch.setenv("GUANGSHU_LAMP_CACHE", str(tmp_path / "env"))
    assert cache_root() == tmp_path / "env"
    monkeypatch.delenv("GUANGSHU_LAMP_CACHE", raising=False)
    root = cache_root()
    assert "光枢" in str(root) and "灯具缓存" in str(root)


def test_search_lamps_local_top_level():
    res = search_lamps(source="local", q="nvc_NLI4961_15w_4000k")
    assert res["ok"] is True and res["count"] == 1
    assert res["items"][0]["item_id"] == "local:nvc_nli4961_15w_4000k"


def test_default_allowed_hosts_contract():
    assert DEFAULT_ALLOWED_HOSTS == {"ieslibrary.com", "www.ieslibrary.com"}


def test_ieslibrary_two_hop_chash_page(tmp_path) -> None:
    """真实 ieslibrary 下载 URL 先返回 TYPO3 cHash 中转页，需二跳取出真 IES 并只缓存 IES。"""
    from pathlib import Path

    sample_ies = _valid_ies()
    chash_path = "/browse/download/ies/000015ace565f5ee57ed63b9e928ef8e/tok99?cHash=abc123"
    hop1_html = (f'<!DOCTYPE html><html><body><a href="{chash_path}">Download IES</a></body></html>').encode("utf-8")
    calls: list[str] = []

    def fake_opener(req, timeout=15.0):
        url = req.full_url
        calls.append(url)
        if "cHash=" in url:
            return FakeResponse(sample_ies)
        return FakeResponse(hop1_html)

    r1 = fetch_lamps(item_id="ieslib:000015ace565f5ee57ed63b9e928ef8e",
                     cache_dir=tmp_path, opener=fake_opener)
    assert r1["ok"] is True and r1["ies_ok"] is True
    assert len(calls) == 2 and "cHash=abc123" in calls[1]
    assert Path(r1["ies_path"]).read_bytes() == sample_ies


def test_search_lamps_local_point_matches_panel_and_downlight():
    res = search_lamps(source="local", kind="point", limit=50)
    assert res["ok"] is True and res["count"] == 19
    kinds = {it.get("kind") for it in res["items"]}
    assert kinds == {"panel", "downlight"}
