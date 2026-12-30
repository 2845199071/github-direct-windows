"""网站访问延迟测量（直连，忽略系统代理）。

每次测量走当前系统解析（包含 hosts 生效结果），因此：
- 加速前测量 = 系统默认 DNS 链路的真实访问延迟；
- 加速后测量 = hosts 写入优选 IP 后的真实访问延迟。
同时拆分 DNS / TCP / TLS / 首字节耗时，便于判断慢在解析还是线路。
"""
from __future__ import annotations

import socket
import ssl
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"


@dataclass
class PingResult:
    key: str                 # 唯一标识（规范化后的 URL）
    label: str               # 表格首列显示文本
    url: str                 # 实际请求的 URL
    ok: bool = False
    ip: str = ""             # 实际连接的 IP
    dns_ms: float = 0.0
    tcp_ms: float = 0.0
    tls_ms: float = 0.0
    ttfb_ms: float = 0.0     # 请求发出 → 收到首字节
    total_ms: float = 0.0    # 开始 → 收到完整响应头（访问延迟）
    status: int = 0
    error: str = ""


def _classify_error(exc: Exception) -> str:
    if isinstance(exc, socket.timeout) or "timed out" in str(exc).lower():
        return "超时"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "证书错误"
    if isinstance(exc, ssl.SSLError):
        return "TLS 握手失败"
    if isinstance(exc, ConnectionResetError):
        return "连接被重置"
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒绝"
    if isinstance(exc, socket.gaierror):
        return "DNS 解析失败"
    return f"{type(exc).__name__}"


def normalize(target: str) -> tuple[str, str, str, int, str]:
    """规范化输入 → (key, label, host, port, path)，供表格预建行与测量共用同一 key。"""
    raw = (target or "").strip()
    if "://" not in raw and raw:
        raw = "https://" + raw
    u = urllib.parse.urlsplit(raw)
    host = (u.hostname or "").lower()
    scheme = u.scheme.lower() if u.scheme.lower() in ("http", "https") else "https"
    port = u.port or (443 if scheme == "https" else 80)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    label = host if path == "/" else f"{host}{path[:32]}"
    key = f"{scheme}://{host}{':' + str(u.port) if u.port else ''}{path}" + (f"?{u.query}" if u.query else "")
    return key, label, host, port, path


def measure(target: str, timeout: float = 6.0) -> PingResult:
    """测量单个网站延迟；target 可为域名或 http(s) 网址。失败返回 ok=False + error。"""
    key, label, host, port, path = normalize(target)
    res = PingResult(key=key, label=label, url=key)
    if not host:
        res.error = "网址无效"
        return res

    t0 = time.perf_counter()
    sock = None
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            raise OSError("无 A 记录")
        res.dns_ms = (time.perf_counter() - t0) * 1000

        ip = infos[0][4][0]
        res.ip = ip
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        t1 = time.perf_counter()
        sock.connect((ip, port))
        res.tcp_ms = (time.perf_counter() - t1) * 1000

        if key.startswith("https://"):
            ctx = ssl.create_default_context()
            t2 = time.perf_counter()
            sock = ctx.wrap_socket(sock, server_hostname=host)
            res.tls_ms = (time.perf_counter() - t2) * 1000
            sock.settimeout(timeout)

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            f"User-Agent: {UA}\r\n"
            "Accept: */*\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii", "ignore")
        t3 = time.perf_counter()
        sock.sendall(req)
        buf = b""
        first_byte = False
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            if not first_byte:
                res.ttfb_ms = (time.perf_counter() - t3) * 1000
                first_byte = True
            buf += chunk
        res.total_ms = (time.perf_counter() - t0) * 1000
        line = buf.split(b"\r\n", 1)[0].decode("iso-8859-1", "replace")
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            res.status = int(parts[1])
            res.ok = True
        else:
            res.error = "响应异常"
        return res
    except Exception as exc:
        res.total_ms = (time.perf_counter() - t0) * 1000
        res.error = _classify_error(exc)
        return res
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def measure_many(targets: list[str], timeout: float = 6.0) -> list[PingResult]:
    """并发测量多个目标，保持输入顺序返回。"""
    items = [t for t in targets if t and t.strip()]
    if not items:
        return []
    workers = min(8, len(items))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="speedtest") as ex:
        return list(ex.map(lambda t: measure(t, timeout), items))
