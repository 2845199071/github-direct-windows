"""网络底层：全程直连（忽略系统代理与代理环境变量）。

- PinnedHTTPSConnection：连接到指定 IP，但 TLS SNI 与证书校验仍针对真实域名；
  这样既能绕开被污染的系统 DNS，又保留完整的 HTTPS 证书校验。
- request()：自动跟随重定向（跨域名时重新查找优选 IP）。
- doh_resolve()：通过公共 DoH 查询 A 记录。
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 GitHubDirect/1.0"
)

# 由 ip_probe.IpCache 注入：域名 -> 优选 IP；返回 None 时走系统 DNS
IP_RESOLVER: Callable[[str], str | None] | None = None


def set_ip_resolver(fn: Callable[[str], str | None] | None) -> None:
    global IP_RESOLVER
    IP_RESOLVER = fn


def _lookup_ip(host: str) -> str | None:
    if IP_RESOLVER is None:
        return None
    try:
        return IP_RESOLVER(host)
    except Exception:
        return None


_ssl_ctx: ssl.SSLContext | None = None


def _default_context() -> ssl.SSLContext:
    global _ssl_ctx
    if _ssl_ctx is None:
        _ssl_ctx = ssl.create_default_context()
    return _ssl_ctx


class _PinnedTCPMixin:
    _pin_ip: str | None = None

    def _open_socket(self) -> socket.socket:
        target = self._pin_ip or self.host
        sock = socket.create_connection((target, self.port), self.timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return sock


class PinnedHTTPSConnection(_PinnedTCPMixin, http.client.HTTPSConnection):
    def __init__(self, host, ip=None, port=443, timeout=15, context=None):
        super().__init__(host, port=port, timeout=timeout, context=context or _default_context())
        self._pin_ip = ip

    def connect(self):
        sock = self._open_socket()
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class PinnedHTTPConnection(_PinnedTCPMixin, http.client.HTTPConnection):
    def __init__(self, host, ip=None, port=80, timeout=15):
        super().__init__(host, port=port, timeout=timeout)
        self._pin_ip = ip

    def connect(self):
        self.sock = self._open_socket()


class Response:
    """薄封装：保证 conn 和 resp 一起关闭。"""

    def __init__(self, conn, resp, url: str, redirects: int = 0):
        self._conn = conn
        self._resp = resp
        self.url = url
        self.status: int = resp.status
        self.headers: dict[str, str] = {k.lower(): v for k, v in resp.getheaders()}
        self.redirects = redirects

    def read(self, n: int | None = -1) -> bytes:
        return self._resp.read(n)

    def close(self) -> None:
        try:
            self._resp.close()
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def _make_conn(scheme: str, host: str, port: int, pin_ip: str | None, timeout: float):
    if scheme == "https":
        return PinnedHTTPSConnection(host, ip=pin_ip, port=port, timeout=timeout)
    return PinnedHTTPConnection(host, ip=pin_ip, port=port, timeout=timeout)


def _send_once(scheme, host, port, path, method, headers, data, timeout, pin_ip):
    conn = _make_conn(scheme, host, port, pin_ip, timeout)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        return conn, resp
    except Exception:
        conn.close()
        raise


def request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 15,
    ip: str | None = None,
    max_redirects: int = 8,
    data: bytes | None = None,
    unpinned_retry_status: tuple[int, ...] = (),
) -> Response:
    """发送 HTTP(S) 请求并跟随重定向；返回未关闭的 Response，调用方需 close()。

    unpinned_retry_status：使用优选 IP 时若收到这些状态码（常见于"边缘节点不服务该签名 URL"），
    自动改用系统 DNS 重试同一跳一次。
    """
    hdrs = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if headers:
        hdrs.update(headers)
    hdrs.pop("Host", None)  # Host 由 http.client 依据域名自动生成
    cur_method, cur_data, cur_url = method, data, url
    pin_host = _host_of(url) if ip else ""

    for hop in range(max_redirects + 1):
        u = urllib.parse.urlsplit(cur_url)
        scheme = (u.scheme or "").lower()
        host = (u.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            raise ValueError(f"不支持的链接: {cur_url}")
        port = u.port or (443 if scheme == "https" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        pin = ip if (ip and host == pin_host) else _lookup_ip(host)

        try:
            conn, resp = _send_once(scheme, host, port, path, cur_method, hdrs, cur_data, timeout, pin)
        except Exception:
            if not pin:
                raise
            # 优选 IP 连接失败（超时/被重置）→ 自动退回系统 DNS 再试一次
            conn, resp = _send_once(scheme, host, port, path, cur_method, hdrs, cur_data, timeout, None)

        if pin and unpinned_retry_status and resp.status in unpinned_retry_status:
            # 该优选 IP 对此请求不可用（例如 CDN 边缘不认签名 URL）→ 用系统 DNS 重试这一跳
            try:
                resp.read(65536)
            except Exception:
                pass
            conn.close()
            conn, resp = _send_once(scheme, host, port, path, cur_method, hdrs, cur_data, timeout, None)

        if resp.status in (301, 302, 303, 307, 308):
            loc = resp.getheader("Location")
            try:
                resp.read(65536)
            except Exception:
                pass
            conn.close()
            if not loc:
                raise IOError(f"重定向缺少 Location: {cur_url}")
            cur_url = urllib.parse.urljoin(cur_url, loc)
            if resp.status == 303 or (resp.status in (301, 302) and cur_method == "POST"):
                cur_method, cur_data = "GET", None
            continue

        return Response(conn, resp, cur_url, redirects=hop)

    raise IOError("重定向次数过多")


# ---------------- DoH ----------------

DOH_ENDPOINTS = (
    "https://dns.alidns.com/resolve?name={name}&type=A",
    "https://doh.pub/dns-query?name={name}&type=A",
)


def _doh_one(template: str, name: str, timeout: float) -> list[str]:
    url = template.format(name=urllib.parse.quote(name))
    try:
        with request(url, headers={"Accept": "application/dns-json"}, timeout=timeout) as r:
            if r.status != 200:
                return []
            payload = json.loads(r.read().decode("utf-8", "replace"))
        out: list[str] = []
        for ans in payload.get("Answer") or []:
            if ans.get("type") != 1:
                continue
            data = str(ans.get("data", ""))
            try:
                ipaddress.IPv4Address(data)
            except ValueError:
                continue
            out.append(data)
        return out
    except Exception:
        return []


def doh_resolve(name: str, timeout: float = 5.0) -> list[str]:
    """并发查询多个 DoH 端点，按端点顺序返回去重后的 IPv4 列表。"""
    with ThreadPoolExecutor(max_workers=len(DOH_ENDPOINTS)) as ex:
        results = list(ex.map(lambda tpl: _doh_one(tpl, name, timeout), DOH_ENDPOINTS))
    seen: list[str] = []
    for lst in results:
        for ip in lst:
            if ip not in seen:
                seen.append(ip)
    return seen


def system_resolve(name: str) -> list[str]:
    """系统 DNS 解析出的 IPv4 列表（可能包含被污染的地址，调用方需实测）。"""
    out: list[str] = []
    try:
        for info in socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM):
            ip = info[4][0]
            if ip not in out:
                out.append(ip)
    except Exception:
        pass
    return out
