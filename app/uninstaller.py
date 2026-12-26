"""卸载辅助：等待主进程退出后，由独立 cmd 脚本删除程序目录与数据目录。

Windows 上正在运行的 exe 及其 _internal 目录被占用，无法由自身直接删除，
因此写一个独立的临时批处理到 %TEMP%，主进程退出后再执行清理。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from app.config import data_dir


def installed_app_dir() -> Path | None:
    """打包版返回 exe 所在目录；源码调试模式返回 None（禁止误删开发目录）。"""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    app_dir = exe.parent
    # 安全校验：只允许删除确实是我们程序所在的目录
    if exe.name.lower() != "githubdirect.exe":
        return None
    if not (app_dir / "_internal").exists():
        return None
    forbidden = {
        Path(tempfile.gettempdir()).resolve(),
        Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(),
        Path.home().resolve(),
    }
    if app_dir.resolve() in forbidden:
        return None
    return app_dir


def build_cleanup_script(pid: int, app_dir: Path, data_dir: Path, script_path: Path) -> None:
    """生成 GBK 编码、CRLF 的清理脚本。"""
    a = str(app_dir).replace('"', "")
    d = str(data_dir).replace('"', "")
    cmd = f"""@echo off
chcp 936 >nul
setlocal
set /a waited=0
:wait
tasklist /FI "PID eq {pid}" /NH | findstr /I "{pid}" >nul
if errorlevel 1 goto cleanup
set /a waited+=1
if %waited% GEQ 60 goto cleanup
ping -n 2 127.0.0.1 >nul
goto wait
:cleanup
set /a tries=0
:retry
if exist "{a}" rmdir /S /Q "{a}"
if exist "{d}" rmdir /S /Q "{d}"
if not exist "{a}" if not exist "{d}" goto done
set /a tries+=1
if %tries% GEQ 15 goto done
ping -n 2 127.0.0.1 >nul
goto retry
:done
del /F /Q "%~f0"
"""
    script_path.write_text(cmd, encoding="gbk", newline="\r\n")


def launch_cleanup() -> Path | None:
    """启动独立清理进程；返回脚本路径，失败返回 None。"""
    app_dir = installed_app_dir()
    if app_dir is None:
        return None
    target_data = data_dir()
    pid = os.getpid()
    script = Path(tempfile.gettempdir()) / f"ghd_uninstall_{pid}.cmd"
    build_cleanup_script(pid, app_dir, target_data, script)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        ["cmd.exe", "/c", str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return script
