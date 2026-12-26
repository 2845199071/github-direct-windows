"""优选 GitHub 各域名的最快直连 IP。

候选来源：
1. 系统 DNS 与公共 DoH（dns.alidns.com / doh.pub）的解析结果
2. GitHub 官方公布的 IP 段（https://api.github.com/meta，本地缓存 24 小时）
3. 少量公开的 GitHub 任播 IP 作为兜底

每个候选 IP 都用真实域名做 TLS 握手（校验证书）+ HTTP 探测，按总耗时排序；
失败的（连接超时 / TLS 被重置 / 证书不匹配）一律淘汰。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from app import netcore
from app.config import data_dir

_log = logging.getLogger(__name__)

# 界面展示 + 写入 hosts 的域名（顺序即表格顺序）
CORE_DOMAINS = (
    "github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "github.githubassets.com",
    "avatars.githubusercontent.com",
)

# 探测时请求的路径（任何 <500 的 HTTP 响应都说明"域名 + IP + 证书"这条链路可用）
PROBE_PATHS = {
    "github.com": "/",
    "api.github.com": "/",
    "raw.githubusercontent.com": "/github/gitignore/main/Python.gitignore",
    "codeload.github.com": "/octocat/Hello-World/zip/refs/heads/master",
    "objects.githubusercontent.com": "/",
    "release-assets.githubusercontent.com": "/",
    "gist.github.com": "/",
    "github.githubassets.com": "/",
    "avatars.githubusercontent.com": "/",
}

_CDN_BLOB_HOSTS = {
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}


def _validate(domain: str, resp) -> bool:
    """不同域名的"正确边缘节点"响应特征不同，不能只看状态码（例如把 github.com 的 IP
    填给 api.github.com / codeload.github.com 会得到 301 跳回 github.com 首页）。"""
    s = resp.status
    ct = (resp.getheader("Content-Type") or "").lower()
    if domain == "github.com":
        return s == 200 and "text/html" in ct
    if domain == "api.github.com":
        return s == 200 and "json" in ct
    if domain == "raw.githubusercontent.com":
        return s == 200
    if domain == "codeload.github.com":
        return s == 200 and ("zip" in ct or "octet-stream" in ct)
    if domain in _CDN_BLOB_HOSTS:
        # 未带签名的根路径：正确的 blob 边缘返回 400/403/404；错误边缘会 301 跳回 github.com
        return s in (400, 403, 404)
    if domain == "gist.github.com":
        return s == 200 or (s in (301, 302) and "github.com" in (resp.getheader("Location") or ""))
    if domain == "github.githubassets.com":
        return s in (200, 304, 404)
    if domain == "avatars.githubusercontent.com":
        return s in (200, 302, 304, 404)
    # 未知域名：3xx 多为被错误边缘跳到首页，一律不算可用
    return (200 <= s < 300) or (400 <= s < 500)

# 公开的 GitHub IP（官方文档/长期稳定任播地址），仅作兜底候选
ANCHOR_IPS = (
    "20.205.243.166",
    "20.205.243.161",
    "20.205.243.168",
    "140.82.112.3",
    "140.82.113.3",
    "140.82.114.3",
    "140.82.116.3",
    "185.199.108.133",
    "185.199.109.133",
    "185.199.110.133",
    "185.199.111.133",
)

META_URL = "https://api.github.com/meta"
META_CACHE_FILE = "gh_meta_cache.json"
META_TTL = 24 * 3600
IP_CACHE_FILE = "ip_cache.json"
IP_CACHE_TTL = 12 * 3600


@dataclass
class ProbeResult:
    domain: str
    ip: str
    ok: bool
    latency_ms: float = 0.0
    status: int = 0
    error: str = ""


@dataclass
class DomainOutcome:
    domain: str
    best: ProbeResult | None = None
    results: list[ProbeResult] = field(default_factory=list)
    candidates: int = 0

    @property
    def ok(self) -> bool:
        return self.best is not None


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, obj) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:
        _log.warning("写缓存失败 %s: %s", path, exc)


# ---------------- GitHub 官方 IP 段 ----------------

_meta_lock = threading.Lock()
_meta_ips: list[str] | None = None


def _ips_from_meta(meta: dict) -> list[str]:
    nets: list[ipaddress.IPv4Network] = []
    for key in ("web", "git", "api", "hooks", "pages"):
        for cidr in meta.get(key) or []:
            try:
                net = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                continue
            if isinstance(net, ipaddress.IPv4Network) and net not in nets:
                nets.append(net)

    out: list[str] = []

    def add(ip: ipaddress.IPv4Address) -> None:
        s = str(ip)
        if s not in out:
            out.append(s)

    # 小网段（/28 及更小）全部枚举；大网段按常见主机位采样
    for net in sorted(nets, key=lambda n: n.prefixlen, reverse=True):
        if net.prefixlen >= 28:
            for ip in net.hosts():
                add(ip)
        elif net.prefixlen >= 22:
            for off in (3, 4, 6, 133, 153):
                if off < net.num_addresses:
                    add(net.network_address + off)
        else:
            for off in (3, 4, 6):
                if off < net.num_addresses:
                    add(net.network_address + off)
    return out


def fetch_meta_ips(force: bool = False, timeout: float = 8.0) -> list[str]:
    """获取 GitHub 官方 IP 候选（带 24h 本地缓存；失败时回退旧缓存或锚点）。"""
    global _meta_ips
    with _meta_lock:
        if _meta_ips is not None and not force:
            return list(_meta_ips)
        cache_path = data_dir() / META_CACHE_FILE
        cached = _load_json(cache_path, None)
        if (
            not force
            and isinstance(cached, dict)
            and time.time() - float(cached.get("ts", 0)) < META_TTL
            and cached.get("ips")
        ):
            _meta_ips = list(cached["ips"])
            return list(_meta_ips)

        ips: list[str] = []
        try:
            with netcore.request(
                META_URL, headers={"Accept": "application/vnd.github+json"}, timeout=timeout
            ) as r:
                if r.status == 200:
                    ips = _ips_from_meta(json.loads(r.read().decode("utf-8", "replace")))
        except Exception as exc:
            _log.warning("获取 GitHub meta 失败: %s", exc)

        if ips:
            _meta_ips = ips
            _save_json(cache_path, {"ts": time.time(), "ips": ips})
        elif isinstance(cached, dict) and cached.get("ips"):
            _meta_ips = list(cached["ips"])
        else:
            _meta_ips = list(ANCHOR_IPS)
        return list(_meta_ips)


# ---------------- 候选收集 ----------------

_good_ips: list[str] = []
_good_lock = threading.Lock()


def _remember_good(ip: str) -> None:
    with _good_lock:
        if ip in _good_ips:
            _good_ips.remove(ip)
        _good_ips.insert(0, ip)
        del _good_ips[24:]


def gather_candidates(domain: str) -> list[str]:
    """汇总某域名的候选 IP，按可信度/来源排序去重。"""
    ordered: list[str] = []

    def add(ip: str) -> None:
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            return
        if ip not in ordered:
            ordered.append(ip)

    # 0) 本次会话里其它域名已验证可用的 IP（大概率同样服务本域名，最快）
    with _good_lock:
        for ip in list(_good_ips):
            add(ip)
    # 1) 该域名自己的 DoH / 系统 DNS 结果（域名专属，最可能是正确边缘；是否可用仍靠实测）
    try:
        for ip in netcore.doh_resolve(domain, timeout=4.0):
            add(ip)
    except Exception:
        pass
    for ip in netcore.system_resolve(domain):
        add(ip)
    # 2) 官方网段候选（/32、/28 等小段在最前；DNS 被污染或没结果时的主力后备）
    for ip in fetch_meta_ips():
        add(ip)
    # 3) 兜底锚点
    for ip in ANCHOR_IPS:
        add(ip)
    return ordered


# ---------------- 单 IP 探测 ----------------

PROBE_READ_BYTES = 8192   # 必须真正读到正文才算可用（只回响应头但正文卡死的边缘节点不能用）


def _probe_once(domain: str, ip: str | None, timeout: float) -> ProbeResult:
    """真实 GET 并读取一小段正文：校验 TLS 证书 + 响应特征 + 正文确实能收到。

    只用 HEAD 会误判：有些边缘 IP 会很快返回 200 响应头，但 GET 正文一直卡住
    （浏览器表现为"响应时间过长"），所以这里必须读到正文。
    """
    path = PROBE_PATHS.get(domain, "/")
    t0 = time.perf_counter()
    conn = None
    try:
        conn = netcore.PinnedHTTPSConnection(domain, ip=ip, port=443, timeout=timeout)
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": netcore.UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        body = resp.read(PROBE_READ_BYTES)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = _validate(domain, resp) and (resp.status != 200 or len(body) > 0)
        return ProbeResult(domain, ip or "", ok, ms, resp.status, "" if ok else f"HTTP {resp.status}")
    except Exception as exc:
        ms = (time.perf_counter() - t0) * 1000.0
        return ProbeResult(domain, ip or "", False, ms, 0, f"{type(exc).__name__}: {exc}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# 供界面健康检查复用
check_ip = _probe_once


def probe_ip(domain: str, ip: str, timeout: float = 2.5) -> ProbeResult:
    """探测单个 IP；"快速失败"（连接被重置/拒绝）重试一次，超时不重试以免拖慢整轮。"""
    res = _probe_once(domain, ip, timeout)
    if not res.ok and res.status == 0 and res.latency_ms < 1200:
        time.sleep(0.1)
        res2 = _probe_once(domain, ip, timeout)
        if res2.ok:
            return res2
        return res if res.latency_ms < res2.latency_ms else res2
    return res


def probe_domain(
    domain: str,
    timeout: float = 2.5,
    max_workers: int = 8,
    stop_if_best_ms: float = 1800.0,
    grace_s: float = 0.8,
    time_budget: float = 18.0,
) -> DomainOutcome:
    """并发探测某域名的候选 IP，返回最快且验证通过的 IP。"""
    cands = gather_candidates(domain)
    outcome = DomainOutcome(domain=domain, candidates=len(cands))
    if not cands:
        return outcome

    t_start = time.perf_counter()
    first_ok_time: float | None = None
    pending: dict = {}
    ex = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=f"probe-{domain}")
    try:
        it = iter(cands)
        submitted_all = False

        def submit_next(n: int) -> None:
            nonlocal submitted_all
            for _ in range(n):
                try:
                    ip = next(it)
                except StopIteration:
                    submitted_all = True
                    break
                fut = ex.submit(probe_ip, domain, ip, timeout)
                pending[fut] = ip

        submit_next(max_workers)
        while pending:
            done, _ = wait(list(pending.keys()), return_when=FIRST_COMPLETED, timeout=0.5)
            now = time.perf_counter()
            for fut in done:
                pending.pop(fut, None)
                try:
                    res: ProbeResult = fut.result()
                except Exception as exc:
                    res = ProbeResult(domain, "?", False, 0.0, 0, str(exc))
                outcome.results.append(res)
                if res.ok:
                    if first_ok_time is None:
                        first_ok_time = now
            outcome.results.sort(key=lambda r: (not r.ok, r.latency_ms))
            best = outcome.results[0] if outcome.results else None
            good = [r for r in outcome.results if r.ok]
            best_good = good[0] if good else None

            # 早停：已有足够快的可用 IP，给同批一点时间后收工
            if (
                best_good is not None
                and best_good.latency_ms <= stop_if_best_ms
                and first_ok_time is not None
                and now - first_ok_time >= grace_s
            ):
                break
            if now - t_start > time_budget:
                break
            if not submitted_all:
                submit_next(max(1, max_workers - len(pending)))
            elif not pending:
                break
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    good = [r for r in outcome.results if r.ok]
    if not good:
        # 首轮全军覆没：多为瞬时重置/封锁窗口，隔一小会儿对候选补测两轮
        by_ip: dict[str, ProbeResult] = {}
        for r in outcome.results:
            if r.ip not in by_ip:
                by_ip[r.ip] = r
        # 优先补测"连接被重置/超时"（status==0）的候选，再补 HTTP 不匹配的
        fast_fail = [ip for ip, r in by_ip.items() if r.status == 0]
        other_fail = [ip for ip, r in by_ip.items() if r.status != 0]
        retry_ips = (fast_fail + other_fail)[:12]
        for rnd in range(2):
            if not retry_ips:
                break
            time.sleep(0.5 if rnd == 0 else 1.2)
            _log.info("优选 %s 首轮无可用结果，第 %d 轮补测 %d 个候选", domain, rnd + 1, len(retry_ips))
            ex2 = ThreadPoolExecutor(
                max_workers=min(6, len(retry_ips)), thread_name_prefix=f"retry{rnd}-{domain}"
            )
            try:
                for res in ex2.map(lambda ip: _probe_once(domain, ip, timeout), retry_ips):
                    if res.ok:
                        outcome.results.append(res)
            finally:
                ex2.shutdown(wait=False, cancel_futures=True)
            good = [r for r in outcome.results if r.ok]
            if good:
                break

    good.sort(key=lambda r: (r.status in (403, 407, 429), r.latency_ms))
    outcome.best = good[0] if good else None
    if outcome.best is not None:
        _remember_good(outcome.best.ip)
    return outcome


def latency_check(domain: str, timeout: float = 4.0) -> ProbeResult:
    """不做 IP 覆盖，直接按当前系统 DNS 访问，测现状是否真正可用（含正文读取）。"""
    return _probe_once(domain, None, timeout)


# ---------------- IP 缓存（供下载器固定 IP 使用） ----------------

class IpCache:
    def __init__(self) -> None:
        self._path = data_dir() / IP_CACHE_FILE
        self._data: dict[str, dict] = {}
        raw = _load_json(self._path, {})
        if isinstance(raw, dict):
            self._data = raw

    def update(self, outcome: DomainOutcome) -> None:
        if outcome.best is not None:
            self._data[outcome.domain] = {
                "ip": outcome.best.ip,
                "latency_ms": round(outcome.best.latency_ms, 1),
                "ts": time.time(),
            }
            self._save()

    def update_many(self, outcomes: dict[str, DomainOutcome]) -> None:
        changed = False
        for dom, oc in outcomes.items():
            if oc.best is not None:
                self._data[dom] = {
                    "ip": oc.best.ip,
                    "latency_ms": round(oc.best.latency_ms, 1),
                    "ts": time.time(),
                }
                changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        _save_json(self._path, self._data)

    def get(self, domain: str) -> dict | None:
        rec = self._data.get(domain)
        if not rec:
            return None
        if time.time() - float(rec.get("ts", 0)) > IP_CACHE_TTL:
            return None
        return rec

    def best_ip(self, host: str) -> str | None:
        rec = self.get(host.lower())
        return str(rec["ip"]) if rec and rec.get("ip") else None

    def as_resolver(self):
        return lambda host: self.best_ip(host)


_default_cache: IpCache | None = None


def get_cache() -> IpCache:
    global _default_cache
    if _default_cache is None:
        _default_cache = IpCache()
    return _default_cache


if __name__ == "__main__":  # 命令行自测: python -m app.ip_probe
    import sys

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    names = sys.argv[1:] or list(CORE_DOMAINS)
    for dom in names:
        t0 = time.perf_counter()
        oc = probe_domain(dom)
        cost = time.perf_counter() - t0
        if oc.best:
            print(
                f"{dom:<32} best={oc.best.ip:<16} {oc.best.latency_ms:6.0f}ms "
                f"status={oc.best.status} tried={len(oc.results)}/{oc.candidates} cost={cost:.1f}s"
            )
        else:
            print(f"{dom:<32} FAILED tried={len(oc.results)}/{oc.candidates} cost={cost:.1f}s")
