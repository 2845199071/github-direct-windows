"""系统 hosts 管理：只维护本程序自己的受管区块，带备份、可一键恢复。

写入需要管理员权限；本模块提供判定、提权重启与刷新 DNS 缓存的工具。
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from app.config import data_dir

_log = logging.getLogger(__name__)

HOSTS_PATH = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"

BEGIN_MARK = "# >>> GitHubDirect BEGIN >>>"
END_MARK = "# <<< GitHubDirect END <<<"

_BLOCK_RE = re.compile(
    r"(?ms)^[ \t]*" + re.escape(BEGIN_MARK) + r".*?^[ \t]*" + re.escape(END_MARK) + r"[ \t]*(?:\r?\n)?"
)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _read_hosts_text(path: Path) -> tuple[str, str]:
    """返回 (文本, 编码)。utf-8 解码失败时按系统 ANSI(GBK) 处理，尽量保留原注释。"""
    raw = path.read_bytes() if path.exists() else b""
    for enc in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(enc), ("utf-8" if enc == "utf-8-sig" else enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8"


def _write_hosts_text(path: Path, text: str, encoding: str) -> None:
    data = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n").encode(encoding, "replace")
    path.write_bytes(data)


def backup_hosts(path: Path | None = None) -> Path | None:
    """把当前 hosts 复制一份到应用数据目录，最多保留最近 10 份。"""
    p = path or HOSTS_PATH
    try:
        bdir = data_dir() / "hosts_backups"
        bdir.mkdir(parents=True, exist_ok=True)
        dst = bdir / f"hosts_{time.strftime('%Y%m%d_%H%M%S')}.bak"
        if p.exists():
            shutil.copy2(p, dst)
        else:
            dst.write_bytes(b"")
        # 清理旧备份
        olds = sorted(bdir.glob("hosts_*.bak"))
        for old in olds[:-10]:
            try:
                old.unlink()
            except OSError:
                pass
        return dst
    except Exception as exc:
        _log.warning("备份 hosts 失败: %s", exc)
        return None


def strip_managed_block(text: str) -> str:
    """去掉受管区块（保留其余内容原样）。"""
    cleaned = _BLOCK_RE.sub("", text)
    # 去掉区块移除后可能留下的连续空行尾部噪声，但不动用户其它内容
    return cleaned


def has_managed_block(path: Path | None = None) -> bool:
    """hosts 中是否存在本程序的受管区块。"""
    try:
        text, _ = _read_hosts_text(path or HOSTS_PATH)
    except Exception:
        return False
    return bool(_BLOCK_RE.search(text))


def current_mapping(path: Path | None = None) -> dict[str, str]:
    """读取受管区块里当前生效的 域名->IP。"""
    p = path or HOSTS_PATH
    try:
        text, _ = _read_hosts_text(p)
    except Exception:
        return {}
    m = _BLOCK_RE.search(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(0).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            ip, host = parts[0], parts[1].lower()
            out[host] = ip
    return out


def build_block(mapping: dict[str, str]) -> str:
    lines = [BEGIN_MARK, "# 由「GitHub直连」自动维护；如需手动修改请改本区块以外的内容"]
    for host, ip in mapping.items():
        if host and ip:
            lines.append(f"{ip:<16} {host}")
    lines.append(END_MARK)
    return "\n".join(lines) + "\n"


def apply_mapping(mapping: dict[str, str], path: Path | None = None) -> None:
    """把映射写入受管区块（覆盖旧区块）。无权限时抛 PermissionError。"""
    p = path or HOSTS_PATH
    backup_hosts(p)
    text, enc = _read_hosts_text(p)
    cleaned = strip_managed_block(text).rstrip("\r\n")
    if cleaned:
        cleaned += "\n\n"
    new_text = cleaned + build_block(mapping)
    try:
        _write_hosts_text(p, new_text, enc)
    except PermissionError:
        raise
    except OSError as exc:
        if getattr(exc, "winerror", None) == 5:
            raise PermissionError(str(exc)) from exc
        raise


def restore_hosts(path: Path | None = None) -> bool:
    """移除受管区块。返回是否原本存在区块。无权限抛 PermissionError。"""
    p = path or HOSTS_PATH
    text, enc = _read_hosts_text(p)
    if not _BLOCK_RE.search(text):
        return False
    backup_hosts(p)
    new_text = strip_managed_block(text).rstrip("\r\n") + "\n"
    try:
        _write_hosts_text(p, new_text, enc)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 5:
            raise PermissionError(str(exc)) from exc
        raise
    return True


def hosts_writable() -> bool:
    try:
        with open(HOSTS_PATH, "r+b"):
            return True
    except Exception:
        return False


def flush_dns() -> bool:
    """刷新系统 DNS 缓存。"""
    try:
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        subprocess.run(
            ["ipconfig", "/flushdns"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=15,
            check=False,
        )
        return True
    except Exception as exc:
        _log.warning("刷新 DNS 失败: %s", exc)
        return False


def relaunch_elevated(args: list[str]) -> bool:
    """以管理员身份重新启动本程序执行辅助命令（弹 UAC）。"""
    try:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = args
        else:
            exe = sys.executable
            entry = Path(__file__).resolve().parent / "main.py"
            params = [str(entry), *args]
        duty = "执行 GitHub直连 的 hosts 修改"
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, subprocess.list2cmdline(params), str(Path.cwd()), 1
        )
        _log.info("请求提权: %s (ret=%s)", duty, ret)
        return int(ret) > 32
    except Exception as exc:
        _log.warning("提权失败: %s", exc)
        return False
