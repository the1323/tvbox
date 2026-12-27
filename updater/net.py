"""网络请求：统一的 UA、超时、重试和大小限制。"""
import ipaddress
import json
import threading
import time
from collections import defaultdict
from urllib.parse import urlsplit

import requests
import urllib3

UA = {"User-Agent": "okhttp/4.12.0"}  # 和 TVBox 客户端一致
PER_HOST = 3  # 对同一家服务器的并发上限；太猛会被限流，把好源误判成坏源
_local = threading.local()
_gates = defaultdict(lambda: threading.BoundedSemaphore(PER_HOST))
_gates_lock = threading.Lock()


class FetchError(Exception):
    """retry 表示值得重试（限流、断线、服务器临时错误）。"""

    def __init__(self, msg, retry=True):
        super().__init__(msg)
        self.retry = retry


def gate(url):
    host = (urlsplit(url).hostname or "").split(".")
    with _gates_lock:
        return _gates[".".join(host[-2:])]


def http_error(r):
    body = r.raw.read(2000, decode_content=True) or b""
    if b"region has been denied" in body or r.status_code == 451:
        return FetchError("屏蔽了本地区", retry=False)
    return FetchError(f"HTTP {r.status_code}", retry=r.status_code == 429 or r.status_code >= 500)


def session():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update(UA)
    return _local.s


def is_public_url(url):
    """候选地址来自第三方仓库，拒绝指向本机或内网的地址。"""
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        p.port  # 端口非法时抛 ValueError
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".lan", ".internal", ".localhost"))


def fetch(url, params=None, timeout=10, deadline=20, max_bytes=16 << 20, headers=None, tries=1):
    """返回 (内容, 最终网址, 耗时秒)。deadline 限制整次下载的总时长。"""
    err = None
    for attempt in range(tries):
        if attempt:
            time.sleep(2 * attempt)
        try:
            with gate(url):
                start = time.monotonic()
                r = session().get(url, params=params, timeout=(6, timeout), stream=True, headers=headers)
                with r:
                    return _read(r, start, max_bytes, deadline)
        except FetchError as e:
            err = e
            if not e.retry:
                break
        except (requests.RequestException, urllib3.exceptions.HTTPError, OSError, ValueError) as e:
            err = FetchError(type(e).__name__)
    raise err


def _read(r, start, max_bytes, deadline):
    if r.status_code >= 400:
        raise http_error(r)
    buf = bytearray()
    for chunk in r.iter_content(65536):
        buf += chunk
        if len(buf) > max_bytes:
            raise FetchError("文件过大", retry=False)
        if time.monotonic() - start > deadline:
            raise FetchError("下载太慢")
    return bytes(buf), r.url, time.monotonic() - start


def fetch_json(url, params=None, tries=2, **kw):
    body, _, took = fetch(url, params, tries=tries, max_bytes=8 << 20, **kw)
    try:
        data = json.loads(body.decode("utf-8-sig", "replace"), strict=False)
    except ValueError:
        text = " ".join(body[:60].decode("utf-8", "replace").split())
        raise FetchError(f"返回的不是 JSON：{text}")
    if not isinstance(data, dict):
        raise FetchError("JSON 结构不对")
    return data, took
