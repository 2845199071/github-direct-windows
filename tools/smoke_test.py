"""自检脚本（开发/发版前运行）。

    python tools/smoke_test.py           逻辑测试 + 联网测试（优选 IP、解析、下载、暂停续传）
    python tools/smoke_test.py --offline 只跑不联网的逻辑测试

退出码 0 表示全部通过。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import downloader, hosts_manager, ip_probe, latency, netcore, url_parser  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (f"  {detail}" if detail else ""))


def test_hosts_logic() -> None:
    print("== hosts 逻辑 ==")
    tmp = Path(tempfile.mkdtemp(prefix="ghd_hosts_")) / "hosts"
    tmp.write_text("# 用户注释\r\n127.0.0.1 localhost\r\n", encoding="utf-8")
    m1 = {"github.com": "20.205.243.166", "api.github.com": "20.205.243.168"}
    hosts_manager.apply_mapping(m1, path=tmp)
    check("写入受管区块", hosts_manager.current_mapping(tmp) == m1)
    hosts_manager.apply_mapping({"github.com": "20.247.166.64"}, path=tmp)
    txt = tmp.read_text(encoding="utf-8")
    check("覆盖旧区块（不叠加）", txt.count(hosts_manager.BEGIN_MARK) == 1 and "api.github.com" not in txt.split(hosts_manager.BEGIN_MARK)[1])
    check("保留用户原有内容", "127.0.0.1 localhost" in txt and "用户注释" in txt)
    ok = hosts_manager.restore_hosts(tmp)
    after = tmp.read_text(encoding="utf-8")
    check("恢复默认（移除区块）", ok and hosts_manager.BEGIN_MARK not in after and "127.0.0.1 localhost" in after)
    check("重复恢复返回 False", hosts_manager.restore_hosts(tmp) is False)

    tmp2 = Path(tempfile.mkdtemp(prefix="ghd_hosts_")) / "hosts"
    tmp2.write_bytes("# 中文注释\r\n".encode("gbk"))
    hosts_manager.apply_mapping(m1, path=tmp2)
    check("GBK 注释编码保留", tmp2.read_bytes().decode("gbk").startswith("# 中文注释"))
    hosts_manager.restore_hosts(tmp2)
    check("GBK 恢复后仍正常", tmp2.read_bytes().decode("gbk").startswith("# 中文注释"))


def test_parse_logic() -> None:
    print("== 链接解析（离线） ==")
    cases = [
        ("BurntSushi/ripgrep", "choices", "", ""),
        ("https://github.com/BurntSushi/ripgrep", "choices", "", ""),
        ("https://github.com/BurntSushi/ripgrep/releases/download/1.0/foo.zip", "file",
         "https://github.com/BurntSushi/ripgrep/releases/download/1.0/foo.zip", "foo.zip"),
        ("https://github.com/a/b/archive/refs/heads/main.zip", "file",
         "https://codeload.github.com/a/b/zip/refs/heads/main", "b-main.zip"),
        ("https://github.com/a/b/blob/main/dir/file.txt", "file",
         "https://raw.githubusercontent.com/a/b/main/dir/file.txt", "file.txt"),
        ("https://github.com/a/b/raw/main/dir/file.txt", "file",
         "https://raw.githubusercontent.com/a/b/main/dir/file.txt", "file.txt"),
        ("http://github.com/a/b/releases/download/v1/app.exe", "file",
         "https://github.com/a/b/releases/download/v1/app.exe", "app.exe"),
        ("https://raw.githubusercontent.com/a/b/main/README.md", "file",
         "https://raw.githubusercontent.com/a/b/main/README.md", "README.md"),
        ("https://codeload.github.com/a/b/zip/refs/heads/main", "file",
         "https://codeload.github.com/a/b/zip/refs/heads/main", "b-main.zip"),
    ]
    for text, kind, url, fn in cases:
        try:
            r = url_parser.parse_input(text)
            good = r.kind == kind and (not url or r.url == url) and (not fn or r.filename == fn)
            check(f"解析 {text[:58]}", good, f"-> {r.kind} {r.url[:60]} {r.filename}")
        except Exception as exc:
            check(f"解析 {text[:58]}", False, f"异常 {exc}")
    for bad in ("", "https://example.com/a.zip", "https://github.com/a/b/issues/1"):
        try:
            url_parser.parse_input(bad)
            check(f"拒绝 {bad[:40]}", False)
        except url_parser.ResolveError:
            check(f"拒绝 {bad[:40]}", True)


def test_download_logic() -> None:
    print("== 下载器离线逻辑 ==")
    check("文件名清洗", downloader.sanitize_filename('a<b>:c?"d|e*.zip') == "a_b__c__d_e_.zip")
    check("保留名加前缀", downloader.sanitize_filename("CON.txt").startswith("_"))
    d = Path(tempfile.mkdtemp(prefix="ghd_u_"))
    (d / "x.zip").write_text("1")
    check("重名自动加序号", downloader.unique_path(d, "x.zip").name == "x (1).zip")
    check("Content-Disposition 解析",
          downloader.parse_cd_filename("attachment; filename=\"a.zip\"") == "a.zip"
          and downloader.parse_cd_filename("attachment; filename*=UTF-8''%E4%B8%AD.zip") == "中.zip")
    segs = downloader.DownloadTask("https://x", d, threads=8)._plan_segments(10 * 1024 * 1024)
    check("分段规划覆盖完整", sum(s.length for s in segs) == 10 * 1024 * 1024 and segs[-1].end == 10 * 1024 * 1024 - 1)
    check("小文件不切碎", len(downloader.DownloadTask("https://x", d, threads=8)._plan_segments(300 * 1024)) == 1)


def test_network() -> None:
    print("== 联网：优选 IP ==")
    cache = ip_probe.get_cache()
    outcomes = {}
    for dom in ip_probe.CORE_DOMAINS:
        t0 = time.time()
        oc = ip_probe.probe_domain(dom)
        outcomes[dom] = oc
        if oc.best:
            cache.update(oc)
        check(f"优选 {dom}", oc.best is not None,
              (f"-> {oc.best.ip} {oc.best.latency_ms:.0f}ms" if oc.best else "未找到可用 IP") + f" ({time.time() - t0:.1f}s)")
    netcore.set_ip_resolver(cache.as_resolver())
    if not outcomes.get("github.com") or outcomes["github.com"].best is None:
        print("  github.com 当前无法直连，跳过后续联网测试")
        return

    print("== 联网：API 解析 ==")
    try:
        res = url_parser.resolve("cli/cli")
        check("解析 cli/cli 附件列表", res.kind == "choices" and len(res.assets) > 1, f"{len(res.assets)} 项")
        win_asset = next((a for a in res.assets if a.name.endswith("windows_amd64.zip")), None)
    except Exception as exc:
        win_asset = None
        check("解析 cli/cli 附件列表", False, str(exc)[:90])

    print("== 联网：断点续传 + 多线程下载 ==")
    if win_asset is None:
        # 退而求其次：ripgrep 固定版本附件
        win_asset = url_parser.Asset(
            "ripgrep-14.1.1-x86_64-pc-windows-msvc.zip",
            "https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/ripgrep-14.1.1-x86_64-pc-windows-msvc.zip",
        )
    dl_dir = Path(tempfile.mkdtemp(prefix="ghd_dl_"))
    task = downloader.DownloadTask(win_asset.url, dl_dir, filename=win_asset.name, threads=6)
    task.start()
    # 尝试中途暂停一次（小文件可能瞬间下完，未暂停到就跳过）
    pause_deadline = time.time() + 100
    paused_ok = False
    while time.time() < pause_deadline:
        if task.state == "downloading" and 0 < task.downloaded < max(1, task.total) * 0.9:
            task.pause()
            task.wait(15)
            if task.state == "paused":
                paused_ok = True
                part_exists = task.part_path is not None and task.part_path.exists()
                state_exists = task._state_file() is not None and task._state_file().exists()
                check("暂停后保留 .part 与状态文件", part_exists and state_exists)
                print(f"  暂停于 {task.downloaded}/{task.total} 字节，继续下载…")
                task.resume()
            break
        if task.state in ("done", "error"):
            break
        time.sleep(0.02)
    if not paused_ok:
        print("  （文件太小或网络太快，未触发暂停；继续等待下载完成）")
    task.wait(150)
    check("下载完成", task.state == "done", f"state={task.state} err={task.error!r}")
    if task.state == "done" and task.final_path and task.final_path.exists():
        size = task.final_path.stat().st_size
        expect = win_asset.size or task.total
        check("文件大小一致", expect == 0 or size == expect, f"{size} vs {expect}")
        check("ZIP 文件完整", zipfile.is_zipfile(task.final_path))
        cost = max(0.001, task.finished_at - task.started_at)
        print(f"  下载速度：{size / cost / 1e6:.2f} MB/s（{size / 1e6:.1f} MB / {cost:.1f}s，{task.threads} 线程）")

    print("== 联网：仓库源码 ZIP（codeload，不分段/分段兼容） ==")
    zip_url = "https://codeload.github.com/octocat/Hello-World/zip/refs/heads/master"
    t2 = downloader.DownloadTask(zip_url, dl_dir, filename="hello.zip", threads=4)
    t2.start()
    t2.wait(60)
    check("codeload ZIP 下载", t2.state == "done" and t2.final_path and zipfile.is_zipfile(t2.final_path),
          f"state={t2.state} err={t2.error!r}")


def test_local_download() -> None:
    """用本机临时 HTTP 服务确定性验证：分段并发、暂停/续传、无 Range 回落单线程。"""
    import hashlib
    import random
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    print("== 下载引擎（本地服务，确定性） ==")
    size = 12 * 1024 * 1024
    payload = random.Random(42).randbytes(size)
    digest = hashlib.sha256(payload).hexdigest()
    state = {"ranges": True}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # 静默
            pass

        def do_GET(self):  # noqa: N802
            rng = self.headers.get("Range")
            if state["ranges"] and rng and rng.startswith("bytes="):
                a_s, b_s = rng[6:].split("-")
                a = int(a_s)
                b = int(b_s) if b_s else size - 1
                end = min(size - 1, b)
                data = payload[a:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{end}/{size}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                try:
                    for i in range(0, len(data), 65536):
                        self.wfile.write(data[i:i + 65536])
                        time.sleep(0.02)   # 约 3MB/s / 连接，便于稳定触发暂停
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                for i in range(0, size, 65536):
                    self.wfile.write(payload[i:i + 65536])
                    time.sleep(0.012)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        tmp = Path(tempfile.mkdtemp(prefix="ghd_local_"))
        # --- 1) 分段 + 暂停 + 续传 ---
        task = downloader.DownloadTask(base + "/big.bin", tmp, filename="big.bin", threads=4)
        task.start()
        paused = False
        deadline = time.time() + 20
        while time.time() < deadline:
            if task.state == "downloading" and task.downloaded > 200 * 1024 and task.downloaded < size * 0.85:
                task.pause()
                task.wait(10)
                if task.state == "paused":
                    paused = True
                    part = task.part_path
                    sf = task._state_file()
                    check("暂停成功并保留断点", part is not None and part.exists() and sf is not None and sf.exists(),
                          f"已下 {task.downloaded / 1e6:.2f} MB")
                    partial = task.downloaded
                    task.resume()
                    time.sleep(0.4)
                    check("续传后从断点继续（未从头开始）", task.downloaded >= partial)
                break
            if task.state in ("done", "error"):
                break
            time.sleep(0.01)
        check("触发并验证了暂停流程", paused)
        task.wait(40)
        check("分段多线程下载完成", task.state == "done", f"state={task.state} err={task.error!r}")
        if task.final_path and task.final_path.exists():
            check("分段下载内容校验一致", hashlib.sha256(task.final_path.read_bytes()).hexdigest() == digest,
                  f"{task.final_path.stat().st_size} 字节")
        # --- 2) 服务端不支持 Range → 自动回落单线程 ---
        state["ranges"] = False
        t2 = downloader.DownloadTask(base + "/norange.bin", tmp, filename="norange.bin", threads=4)
        t2.start()
        t2.wait(40)
        check("无 Range 时回落单线程下载", t2.state == "done" and t2.final_path is not None
              and hashlib.sha256(t2.final_path.read_bytes()).hexdigest() == digest,
              f"state={t2.state} err={t2.error!r}")
        state["ranges"] = True
        # --- 3) 取消会清理临时文件 ---
        t3 = downloader.DownloadTask(base + "/cancel.bin", tmp, filename="cancel.bin", threads=2)
        t3.start()
        time.sleep(0.25)
        t3.cancel()
        t3.wait(10)
        time.sleep(0.05)
        leftovers = [p for p in tmp.iterdir() if p.name.startswith("cancel.bin")]
        check("取消后清理临时文件", t3.state == "canceled" and not leftovers, f"state={t3.state} left={leftovers}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_latency_local() -> None:
    """本地 HTTP 服务确定性验证延迟测量：正常响应计时、连接失败归类、key 一致性。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    print("== 延迟测量（本地服务，确定性） ==")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            time.sleep(0.15)
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        url = f"http://127.0.0.1:{port}/slow"
        key, _, host, _, _ = latency.normalize(url)
        check("latency.normalize key 一致", key == url and host == "127.0.0.1")
        r = latency.measure(url, timeout=3.0)
        check("延迟测量成功且计时合理", r.ok and r.status == 200 and r.total_ms >= 140 and r.ip == "127.0.0.1",
              f"total={r.total_ms:.0f}ms tcp={r.tcp_ms:.0f}ms ttfb={r.ttfb_ms:.0f}ms")
        r2 = latency.measure("http://127.0.0.1:1/", timeout=2.0)
        check("连接失败正确归类", not r2.ok and bool(r2.error), r2.error)
        many = latency.measure_many([url, url], timeout=3.0)
        check("并发测速保持数量与顺序", len(many) == 2 and all(m.ok for m in many))
    finally:
        srv.shutdown()
        srv.server_close()


def main() -> int:
    offline = "--offline" in sys.argv
    test_hosts_logic()
    test_parse_logic()
    test_download_logic()
    test_local_download()
    test_latency_local()
    if not offline:
        try:
            test_network()
        except Exception as exc:  # 联网测试不允许炸掉整个脚本
            check("联网测试异常", False, f"{type(exc).__name__}: {exc}")
    print("\n==== 结果 ====")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
