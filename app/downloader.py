"""多线程分段下载引擎（纯标准库，全程直连）。

特性：
- 自动跟随 GitHub 重定向，每一跳都按优选 IP 直连
- 支持 Range 的文件按线程数分段并行下载；不支持 Range 的自动退化为单线程流式
- 断点续传：暂停/退出后保留 .ghd.part 与 .ghd.json，再次开始从断点继续
- 实时速度（平滑）与剩余时间
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app import netcore

_log = logging.getLogger(__name__)

CHUNK = 64 * 1024
MIN_SEG = 512 * 1024          # 每个分段至少 512KB，避免小文件切太碎
HTTP_TIMEOUT = 10.0
MAX_RETRY = 4

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class DownloadError(Exception):
    pass


class _RangeUnsupported(Exception):
    pass


def sanitize_filename(name: str) -> str:
    name = (name or "").strip().strip('"').strip("'")
    name = _BAD_CHARS.sub("_", name)
    name = name.rstrip(" .")
    if not name or name in (".", ".."):
        name = "download.bin"
    stem = name.split(".")[0].upper()
    if stem in _RESERVED:
        name = "_" + name
    return name[:180]


def unique_path(directory: Path, filename: str) -> Path:
    p = directory / filename
    if not p.exists():
        return p
    stem, suffix = filename, ""
    if "." in filename:
        # 兼容 .tar.gz
        if filename.lower().endswith(".tar.gz"):
            stem, suffix = filename[:-7], ".tar.gz"
        else:
            stem, suffix = filename.rsplit(".", 1)[0], "." + filename.rsplit(".", 1)[1]
    for i in range(1, 1000):
        cand = directory / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
    return directory / f"{stem} ({uuid.uuid4().hex[:6]}){suffix}"


def parse_cd_filename(cd: str) -> str:
    if not cd:
        return ""
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", cd, re.I)
    if m:
        try:
            return urllib.parse.unquote(m.group(2).strip().strip('"'))
        except Exception:
            pass
    m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I) or re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        return m.group(1).strip()
    return ""


def fmt_bytes(n: float) -> str:
    if n < 0:
        return "--"
    v = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TB"


def fmt_speed(bps: float) -> str:
    return fmt_bytes(bps) + "/s"


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds != seconds or seconds > 86400 * 7:
        return "--"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds // 3600} 小时 {seconds % 3600 // 60} 分"


@dataclass
class Segment:
    start: int
    end: int          # 含 end
    done: int = 0

    @property
    def length(self) -> int:
        return self.end - self.start + 1


@dataclass
class RemoteInfo:
    size: int
    accept_ranges: bool
    filename: str = ""
    final_url: str = ""


def probe_remote(url: str) -> RemoteInfo:
    """用 Range: bytes=0-0 探测文件大小、是否支持分段以及真实文件名。"""
    with netcore.request(
        url,
        headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
        timeout=HTTP_TIMEOUT,
        unpinned_retry_status=(400, 403, 404, 416),
    ) as r:
        cd_name = parse_cd_filename(r.headers.get("content-disposition", ""))
        if r.status == 206:
            cr = r.headers.get("content-range", "")
            m = re.search(r"/(\d+)\s*$", cr)
            total = int(m.group(1)) if m else 0
            r.read(64)
            return RemoteInfo(total, total > 0, cd_name, r.url)
        if r.status == 200:
            cl = r.headers.get("content-length", "")
            total = int(cl) if cl.isdigit() else 0
            # 不读取响应体，直接关闭；200 说明服务端忽略了 Range
            return RemoteInfo(total, False, cd_name, r.url)
        raise DownloadError(f"HTTP {r.status}：{_http_hint(r.status)}")


def _http_hint(status: int) -> str:
    return {
        400: "请求无效",
        403: "没有权限或访问受限",
        404: "文件不存在（可能已被删除或版本号写错）",
        416: "分段请求越界",
        429: "请求过于频繁，请稍候再试",
        500: "GitHub 服务器出错",
        502: "GitHub 网关错误",
        503: "GitHub 服务暂不可用",
        504: "GitHub 网关超时",
    }.get(status, "服务器返回异常")


def _refresh_host_ip(host: str) -> bool:
    """重新探测某域名的最快可用 IP 并写入缓存（供下载器在连接失败时自愈）。"""
    if not host:
        return False
    try:
        from app import ip_probe

        oc = ip_probe.probe_domain(host)
        if oc.best is not None:
            ip_probe.get_cache().update(oc)
            _log.info("刷新优选 IP：%s -> %s (%.0f ms)", host, oc.best.ip, oc.best.latency_ms)
            return True
    except Exception as exc:
        _log.info("刷新 %s 优选 IP 失败: %s", host, exc)
    return False


class DownloadTask:
    def __init__(
        self,
        url: str,
        dest_dir: str | Path,
        filename: str = "",
        threads: int = 8,
        on_update: Callable[["DownloadTask"], None] | None = None,
    ) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.url = url
        self.dest_dir = Path(dest_dir)
        self.filename = sanitize_filename(filename) if filename else ""
        self.threads = max(1, int(threads))
        self.on_update = on_update

        self.state = "queued"       # queued/connecting/downloading/paused/done/error/canceled
        self.error = ""
        self.total = 0              # 0 表示服务端未告知大小
        self.downloaded = 0
        self.speed = 0.0
        self.eta = 0.0
        self.attempt = 0
        self.final_path: Path | None = None
        self.part_path: Path | None = None
        self.started_at = 0.0
        self.finished_at = 0.0

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._pause_req = False
        self._cancel_req = False
        self._thread: threading.Thread | None = None
        self._final_host = ""
        self._refresh_lock = threading.Lock()
        self._refresh_ts: dict[str, float] = {}

    # ---------- 外部控制 ----------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._pause_req = False
        self._cancel_req = False
        self.error = ""
        self.state = "connecting"
        self._emit()
        self._thread = threading.Thread(target=self._run, name=f"dl-{self.id}", daemon=True)
        self._thread.start()

    def resume(self) -> None:
        if self.state in ("paused", "error"):
            self.start()

    def pause(self) -> None:
        if self.state in ("downloading", "connecting", "queued"):
            self._pause_req = True
            self._stop.set()

    def cancel(self) -> None:
        self._cancel_req = True
        self._stop.set()
        if self.state == "queued":
            self.state = "canceled"
            self._emit()

    def discard(self) -> None:
        """取消并清理临时文件（用于已暂停/已失败任务的「移除」）。"""
        self._cancel_req = True
        self._stop.set()
        if not self.active:
            if self.state in ("paused", "error", "queued"):
                self._cleanup_partial()
                self.speed = 0.0
                self.state = "canceled"
                self._emit()

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    @property
    def active(self) -> bool:
        return self.state in ("queued", "connecting", "downloading")

    # ---------- 内部 ----------

    def _emit(self) -> None:
        if self.on_update is not None:
            try:
                self.on_update(self)
            except Exception:
                pass

    def _state_file(self) -> Path | None:
        if self.part_path is None:
            return None
        return self.part_path.with_suffix(self.part_path.suffix + ".json")

    def _save_state(self, segs: list[Segment] | None) -> None:
        sf = self._state_file()
        if sf is None or segs is None:
            return
        data = {
            "url": self.url,
            "filename": self.final_path.name if self.final_path else self.filename,
            "total": self.total,
            "segments": [[s.start, s.end, s.done] for s in segs],
            "saved_at": time.time(),
        }
        try:
            tmp = sf.with_suffix(sf.suffix + ".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, sf)
        except Exception as exc:
            _log.warning("保存下载状态失败: %s", exc)

    def _load_state(self) -> list[Segment] | None:
        sf = self._state_file()
        if sf is None or not sf.exists():
            return None
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
            if data.get("url") != self.url:
                return None
            segs = [Segment(int(a), int(b), int(c)) for a, b, c in data.get("segments") or []]
            if not segs or data.get("total") != self.total:
                return None
            for s in segs:
                if s.done > s.length:
                    return None
                s.done = min(s.done, s.length)
            return segs
        except Exception:
            return None

    def _cleanup_partial(self) -> None:
        for p in (self.part_path, self._state_file()):
            if p is not None:
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
                except Exception as exc:
                    _log.warning("清理临时文件失败 %s: %s", p, exc)

    def _refresh_ip(self, host: str, min_gap: float = 45.0) -> bool:
        """限频地刷新某域名优选 IP（同一任务同一域名 45 秒内只刷一次）。"""
        if not host:
            return False
        now = time.time()
        with self._refresh_lock:
            if now - self._refresh_ts.get(host, 0.0) < min_gap:
                return False
            self._refresh_ts[host] = now
        return _refresh_host_ip(host)

    def _run(self) -> None:
        segs: list[Segment] | None = None
        ranged = False
        try:
            self.dest_dir.mkdir(parents=True, exist_ok=True)
            # 1) 远端信息（失败时刷新该域名优选 IP 再试，最多 3 轮）
            info: RemoteInfo | None = None
            for attempt in range(3):
                try:
                    info = probe_remote(self.url)
                    break
                except DownloadError:
                    raise
                except Exception as exc:
                    if self._cancel_req or self._pause_req:
                        return
                    if attempt >= 2:
                        raise DownloadError(f"无法连接 GitHub：{exc}") from exc
                    host = urllib.parse.urlsplit(self.url).hostname or ""
                    _log.info("探测远端信息失败，刷新 %s 的 IP 后重试: %s", host, exc)
                    self._refresh_ip(host, min_gap=0.0)
                    time.sleep(0.3 * (attempt + 1))
            assert info is not None
            self._final_host = urllib.parse.urlsplit(info.final_url).hostname or ""
            if info.filename and not self.filename:
                self.filename = sanitize_filename(info.filename)
            if not self.filename:
                self.filename = sanitize_filename(Path(urllib.parse.urlsplit(info.final_url).path).name or "download.bin")
            if self.final_path is None:
                self.final_path = unique_path(self.dest_dir, self.filename)
            self.part_path = self.dest_dir / (self.final_path.name + ".ghd.part")
            self.total = info.size

            # 2) 断点状态 or 新分段
            segs = self._load_state() if self.part_path.exists() else None
            if segs is not None:
                ranged = True
                self.downloaded = sum(s.done for s in segs)
                if self.downloaded >= self.total:
                    segs = None  # 已下完，重新来
            if segs is None:
                if info.accept_ranges and self.total > 0:
                    ranged = True
                    segs = self._plan_segments(self.total)
                    with open(self.part_path, "wb") as f:
                        f.truncate(self.total)
                    self.downloaded = 0
                    self._save_state(segs)
                else:
                    ranged = False
                    segs = [Segment(0, self.total - 1 if self.total > 0 else -1, 0)]
                    with open(self.part_path, "wb"):
                        pass
                    self.downloaded = 0

            # 3) 启动工作线程
            self.state = "downloading"
            self.started_at = time.time()
            self._emit()
            stop_flag = {"range_unsupported": False}
            workers: list[threading.Thread] = []
            file_size = self.total if self.total > 0 else -1

            if ranged:
                for seg in segs:
                    if seg.done >= seg.length:
                        continue
                    t = threading.Thread(
                        target=self._range_worker,
                        args=(seg, file_size, stop_flag),
                        name=f"seg-{self.id}",
                        daemon=True,
                    )
                    workers.append(t)
            else:
                seg = segs[0]
                t = threading.Thread(
                    target=self._stream_worker,
                    args=(seg,),
                    name=f"stream-{self.id}",
                    daemon=True,
                )
                workers.append(t)

            for t in workers:
                t.start()

            # 4) 监控循环：速度 + 状态保存
            window: deque[tuple[float, int]] = deque()
            last_save = time.time()
            while any(t.is_alive() for t in workers):
                if self._stop.wait(0.25) and all(not t.is_alive() for t in workers):
                    break
                # 工作线程在 _stop 置位后会自行收尾
                if self._stop.is_set():
                    # 等它们退出（最多 3 秒后强退循环）
                    deadline = time.time() + 3.0
                    while any(t.is_alive() for t in workers) and time.time() < deadline:
                        time.sleep(0.05)
                    break
                now = time.time()
                with self._lock:
                    cur = self.downloaded
                window.append((now, cur))
                while window and now - window[0][0] > 2.0:
                    window.popleft()
                if len(window) >= 2 and window[-1][0] > window[0][0]:
                    inst = (window[-1][1] - window[0][1]) / (window[-1][0] - window[0][0])
                    inst = max(0.0, inst)
                    self.speed = inst if self.speed == 0 else self.speed * 0.4 + inst * 0.6
                    if self.total > 0:
                        self.eta = (self.total - cur) / self.speed if self.speed > 1 else 0.0
                self._emit()
                if time.time() - last_save > 1.0 and ranged:
                    self._save_state(segs)
                    last_save = time.time()

            # 5) 收尾
            if self._cancel_req:
                self._cleanup_partial()
                self.state = "canceled"
                self.speed = 0
                self._emit()
                return
            if self._pause_req:
                if ranged:
                    self._save_state(segs)
                self.speed = 0
                self.state = "paused"
                self._emit()
                return
            if stop_flag["range_unsupported"]:
                # 服务端声称支持 Range 实际不支持 → 回到单流模式重来
                self._restart_single_stream()
                return

            # 工作线程报错（错误信息已写入 self.error）
            if self.error:
                self.state = "error"
                self.speed = 0.0
                self._emit()
                return

            # 检查是否完整
            if self.total > 0 and self.downloaded < self.total:
                raise DownloadError(f"下载不完整（{fmt_bytes(self.downloaded)} / {fmt_bytes(self.total)}）")

            if self.total <= 0:
                self.total = self.downloaded
            dest = self._final_dest()
            self.part_path.replace(dest)
            if self._state_file() is not None:
                try:
                    self._state_file().unlink()
                except FileNotFoundError:
                    pass
            self.finished_at = time.time()
            self.speed = 0.0
            self.state = "done"
            self.final_path = dest
            self.part_path = None
            self._emit()
        except _RangeUnsupported:
            self._restart_single_stream()
        except Exception as exc:
            self.speed = 0.0
            self.error = str(exc) or type(exc).__name__
            self.state = "error"
            if isinstance(exc, (DownloadError, OSError)) or True:
                _log.info("下载失败 %s: %s", self.url, exc)
            self._emit()

    def _final_dest(self) -> Path:
        assert self.final_path is not None
        if self.final_path.exists():
            self.final_path = unique_path(self.dest_dir, self.filename)
        return self.final_path

    def _plan_segments(self, total: int) -> list[Segment]:
        n = min(self.threads, max(1, total // MIN_SEG))
        n = max(1, n)
        base = total // n
        segs: list[Segment] = []
        pos = 0
        for i in range(n):
            length = base + (total - base * n if i == n - 1 else 0)
            if length <= 0:
                break
            segs.append(Segment(pos, pos + length - 1, 0))
            pos += length
        return segs

    def _restart_single_stream(self) -> None:
        """Range 不可用时清空重来，以单线程流式下完整文件。"""
        _log.info("服务端不支持分段，回落单线程: %s", self.url)
        try:
            if self.part_path is not None:
                with open(self.part_path, "wb"):
                    pass
                sf = self._state_file()
                if sf is not None and sf.exists():
                    sf.unlink()
            self.downloaded = 0
            self.total = 0
            self.state = "connecting"
            if self._thread is not None:
                # 由当前线程直接再跑一遍，避免递归线程
                self._stop.clear()
                self._pause_req = False
                self._cancel_req = False
                self._run_stream_only()
                return
        except Exception as exc:
            self.state = "error"
            self.error = str(exc)
            self._emit()

    def _run_stream_only(self) -> None:
        """单线程流式下载（失败时进入 error）。"""
        try:
            assert self.part_path is not None
            self.total = 0
            with open(self.part_path, "wb"):
                pass
            self.state = "downloading"
            self._emit()
            seg = Segment(0, -1, 0)
            t = threading.Thread(target=self._stream_worker, args=(seg,), daemon=True)
            t.start()
            window: deque[tuple[float, int]] = deque()
            while t.is_alive():
                if self._stop.wait(0.25):
                    deadline = time.time() + 3.0
                    while t.is_alive() and time.time() < deadline:
                        time.sleep(0.05)
                    break
                now = time.time()
                with self._lock:
                    cur = self.downloaded
                window.append((now, cur))
                while window and now - window[0][0] > 2.0:
                    window.popleft()
                if len(window) >= 2 and window[-1][0] > window[0][0]:
                    inst = max(0.0, (window[-1][1] - window[0][1]) / (window[-1][0] - window[0][0]))
                    self.speed = inst if self.speed == 0 else self.speed * 0.4 + inst * 0.6
                self._emit()
            if self._cancel_req:
                self._cleanup_partial()
                self.state = "canceled"
                self.speed = 0
                self._emit()
                return
            if self._pause_req:
                self.speed = 0
                self.state = "paused"
                self._emit()
                return
            if self.state == "error":
                return
            if self.downloaded == 0:
                raise DownloadError("没有收到任何数据")
            self.total = self.downloaded
            dest = self._final_dest()
            self.part_path.replace(dest)
            self.finished_at = time.time()
            self.speed = 0.0
            self.state = "done"
            self.final_path = dest
            self.part_path = None
            self._emit()
        except Exception as exc:
            self.speed = 0.0
            self.error = str(exc) or type(exc).__name__
            if self.state != "canceled":
                self.state = "error"
            self._emit()

    # ---------- 工作线程 ----------

    def _stream_worker(self, seg: Segment) -> None:
        """单流：从头写整个文件（不支持 Range 的场景）。"""
        assert self.part_path is not None
        wrote = 0
        try:
            for attempt in range(MAX_RETRY + 1):
                if self._stop.is_set():
                    return
                try:
                    with open(self.part_path, "wb") as f:
                        if wrote:
                            # 流式无法续传，失败即重来
                            wrote = 0
                            with self._lock:
                                self.downloaded = 0
                        with netcore.request(
                            self.url,
                            headers={"Accept-Encoding": "identity"},
                            timeout=HTTP_TIMEOUT,
                            unpinned_retry_status=(400, 403, 404, 416),
                        ) as r:
                            if r.status != 200:
                                raise DownloadError(f"HTTP {r.status}：{_http_hint(r.status)}")
                            while not self._stop.is_set():
                                buf = r.read(CHUNK)
                                if not buf:
                                    break
                                f.write(buf)
                                wrote += len(buf)
                                with self._lock:
                                    self.downloaded = wrote
                            if self._stop.is_set():
                                return
                    with self._lock:
                        self.total = wrote
                    return
                except Exception as exc:
                    self.attempt = attempt + 1
                    if self._stop.is_set():
                        return
                    if attempt >= MAX_RETRY:
                        raise DownloadError(f"下载失败：{exc}") from exc
                    if attempt >= 1:
                        self._refresh_ip(self._final_host)
                    time.sleep(min(0.5 * (attempt + 1), 3.0))
        except Exception as exc:
            self.speed = 0.0
            self.error = str(exc)
            if self.state != "canceled":
                self.state = "error"
            self._emit()

    def _range_worker(self, seg: Segment, file_size: int, stop_flag: dict) -> None:
        assert self.part_path is not None
        failures = 0
        try:
            with open(self.part_path, "r+b") as f:
                while seg.done < seg.length:
                    if self._stop.is_set():
                        return
                    offset = seg.start + seg.done
                    end = seg.end
                    try:
                        with netcore.request(
                            self.url,
                            headers={"Range": f"bytes={offset}-{end}", "Accept-Encoding": "identity"},
                            timeout=HTTP_TIMEOUT,
                            unpinned_retry_status=(400, 403, 404, 416),
                        ) as r:
                            if r.status == 200:
                                # 服务端忽略了 Range：整个文件都会发过来
                                stop_flag["range_unsupported"] = True
                                self._stop.set()
                                return
                            if r.status != 206:
                                raise DownloadError(f"HTTP {r.status}：{_http_hint(r.status)}")
                            f.seek(offset)
                            while seg.done < seg.length and not self._stop.is_set():
                                want = min(CHUNK, seg.length - seg.done)
                                buf = r.read(want)
                                if not buf:
                                    break
                                f.write(buf)
                                seg.done += len(buf)
                                with self._lock:
                                    self.downloaded += len(buf)
                                failures = 0
                        if seg.done < seg.length and not self._stop.is_set():
                            # 连接提前断开：继续下一轮补下
                            failures += 1
                            if failures > MAX_RETRY:
                                raise DownloadError("多次重连后仍未下完")
                            if failures >= 2:
                                self._refresh_ip(self._final_host)
                            time.sleep(0.4 * failures)
                    except DownloadError:
                        raise
                    except Exception as exc:
                        if self._stop.is_set() or stop_flag["range_unsupported"]:
                            return
                        failures += 1
                        self.attempt += 1
                        if failures > MAX_RETRY:
                            raise DownloadError(f"下载失败：{exc}") from exc
                        if failures >= 2:
                            self._refresh_ip(self._final_host)
                        time.sleep(min(0.4 * failures, 2.5))
        except Exception as exc:
            if stop_flag["range_unsupported"]:
                return
            if not (self._pause_req or self._cancel_req):
                self.error = str(exc)
                # 让其它分段尽快停止
                self._stop.set()
