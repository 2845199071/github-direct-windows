"""开发用：验证打包后的 exe。

    python tools/exe_check.py

1. 启动 dist/GitHubDirect/GitHubDirect.exe，等界面出来截屏，再关闭
2. 用非管理员身份调用提权辅助参数，确认能优雅拒绝并写出结果文件（不弹界面）
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import APP_NAME, APP_VERSION  # noqa: E402

EXE = ROOT / "dist" / "GitHubDirect" / "GitHubDirect.exe"
TITLE = f"{APP_NAME} {APP_VERSION}"


def find_window(title: str) -> int:
    user32 = ctypes.windll.user32
    return int(user32.FindWindowW(None, title))


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32),
    ]


def grab_window(hwnd: int, w: int, h: int):
    """用 PrintWindow 抓取窗口内容（不依赖前台/屏幕可用）。"""
    from PIL import Image

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    user32.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT
    bi = _BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(bi)
    bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    return img


def main() -> int:
    if not EXE.exists():
        print("exe 不存在，请先打包:", EXE)
        return 1

    # 1) 辅助模式（非管理员）：应立刻退出并写 done 文件
    tmp = Path(tempfile.mkdtemp(prefix="ghd_exe_"))
    payload = tmp / "payload.json"
    payload.write_text(json.dumps({"mapping": {"github.com": "20.205.243.166"}}), encoding="utf-8")
    done = tmp / "done.json"
    cp = subprocess.run(
        [str(EXE), "--apply-hosts", str(payload), "--done-file", str(done)],
        timeout=30, capture_output=True,
    )
    data = json.loads(done.read_text(encoding="utf-8")) if done.exists() else {}
    print("helper:", cp.returncode, data)
    ok_helper = cp.returncode == 2 and data.get("ok") is False and "管理员" in data.get("error", "")

    # 2) 启动 GUI 并截屏
    proc = subprocess.Popen([str(EXE)], cwd=str(ROOT))
    hwnd = 0
    for _ in range(60):
        time.sleep(0.5)
        hwnd = find_window(TITLE)
        if hwnd:
            break
    ok_gui = False
    if hwnd:
        time.sleep(4.0)  # 等诊断线程出结果
        rect = (ctypes.c_long * 4)()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        img = grab_window(hwnd, w, h)
        out = ROOT / "tools" / "shots" / "04_exe.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        extrema = img.getextrema()
        print("screenshot:", out, img.size, "extrema:", extrema)
        ok_gui = w > 600 and extrema[0][1] > 100  # 非全黑
        # 关闭窗口现会隐藏到托盘继续后台运行，此处直接结束进程用于验证
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
    else:
        print("未找到窗口，进程状态:", proc.poll())
        proc.kill()

    print("RESULT:", "OK" if (ok_helper and ok_gui) else "FAIL", f"(helper={ok_helper}, gui={ok_gui})")
    return 0 if (ok_helper and ok_gui) else 1


if __name__ == "__main__":
    sys.exit(main())
