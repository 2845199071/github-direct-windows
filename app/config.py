"""全局配置与路径。

所有路径均动态推导，不依赖固定盘符或用户名：
- 数据目录：%LOCALAPPDATA%/GitHubDirect（不可用时回退到用户主目录下 .githubdirect）
- 默认下载目录：用户主目录/Downloads（不存在时回退到主目录）
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

APP_NAME = "GitHub直连"
APP_ID = "GitHubDirect"
APP_EXE = "GitHubDirect"
APP_VERSION = "1.0.0"

_log = logging.getLogger(__name__)


def _local_appdata() -> Path | None:
    base = os.environ.get("LOCALAPPDATA")
    if base and Path(base).is_dir():
        return Path(base)
    return None


def data_dir() -> Path:
    """可写的应用数据目录，任何情况下都返回一个已存在、可写的目录。"""
    candidates: list[Path] = []
    la = _local_appdata()
    if la is not None:
        candidates.append(la / APP_ID)
    try:
        candidates.append(Path.home() / ("." + APP_ID.lower()))
    except Exception:  # pragma: no cover - 极端环境拿不到主目录
        pass
    candidates.append(Path(tempfile.gettempdir()) / APP_ID)

    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return cand
        except Exception as exc:  # 目录建不出来 / 不可写 → 回退下一个
            _log.warning("数据目录不可用 %s: %s", cand, exc)
    # 理论上到不了这里，兜底返回系统临时目录
    return Path(tempfile.gettempdir())


def default_download_dir() -> Path:
    home = Path.home()
    dl = home / "Downloads"
    if dl.is_dir():
        return dl
    # 非中文系统或重定向过的环境：尝试「下载」
    dl2 = home / "下载"
    if dl2.is_dir():
        return dl2
    return home


def resource_path(rel: str) -> Path:
    """打包后资源位于 sys._MEIPASS，源码运行时位于项目根目录。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / rel
        if p.exists():
            return p
    return Path(__file__).resolve().parent.parent / rel


SETTINGS_FILE = "settings.json"


class Settings:
    """极简持久化设置（JSON）。"""

    DEFAULTS = {
        "download_dir": "",
        "threads": 8,
    }

    def __init__(self) -> None:
        self._path = data_dir() / SETTINGS_FILE
        self._data = dict(self.DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in self.DEFAULTS:
                    if k in raw:
                        self._data[k] = raw[k]
        except FileNotFoundError:
            pass
        except Exception as exc:
            _log.warning("读取设置失败: %s", exc)
        # 校验 / 兜底
        try:
            self._data["threads"] = max(1, min(16, int(self._data.get("threads", 8))))
        except Exception:
            self._data["threads"] = 8
        dd = str(self._data.get("download_dir") or "").strip()
        if not dd or not Path(dd).is_dir():
            self._data["download_dir"] = str(default_download_dir())

    def save(self) -> None:
        try:
            self._path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            _log.warning("保存设置失败: %s", exc)

    def get(self, key: str):
        return self._data.get(key)

    def set(self, key: str, value) -> None:
        self._data[key] = value
        self.save()


settings = Settings()
