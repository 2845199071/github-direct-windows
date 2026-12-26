"""程序入口。

    python app/main.py                      正常启动
    提权辅助（由主界面自动调用，无需手动执行）：
    GitHubDirect.exe --apply-hosts <payload.json> --done-file <result.json>
    GitHubDirect.exe --restore-hosts --done-file <result.json>
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

# 允许 `python app/main.py` 与 `python -m app.main` 两种跑法
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "app"

from app.config import APP_ID, APP_NAME, APP_VERSION, data_dir  # noqa: E402

_log = logging.getLogger(__name__)


def _setup_logging() -> None:
    try:
        log_file = data_dir() / "app.log"
        handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
    except Exception:
        logging.basicConfig(level=logging.INFO)


# ---------------- 提权辅助模式（无界面） ----------------

def _write_done(done_file: str | None, ok: bool, message: str = "", error: str = "") -> None:
    if not done_file:
        return
    try:
        Path(done_file).write_text(
            json.dumps({"ok": ok, "message": message, "error": error}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def _run_elevated_helper(args: argparse.Namespace) -> int:
    from app import hosts_manager

    _setup_logging()
    if not hosts_manager.is_admin():
        _write_done(args.done_file, False, error="当前进程不是管理员权限")
        return 2
    try:
        if args.apply_hosts:
            payload = json.loads(Path(args.apply_hosts).read_text(encoding="utf-8"))
            mapping = payload.get("mapping") or {}
            mapping = {str(k): str(v) for k, v in mapping.items() if k and v}
            if not mapping:
                raise ValueError("优选结果为空")
            hosts_manager.apply_mapping(mapping)
            hosts_manager.flush_dns()
            _write_done(args.done_file, True, message="已写入 hosts 并刷新 DNS")
            return 0
        if args.restore_hosts:
            hosts_manager.restore_hosts()
            hosts_manager.flush_dns()
            _write_done(args.done_file, True, message="已停止加速：移除 hosts 中的加速记录并刷新 DNS")
            return 0
    except PermissionError as exc:
        _write_done(args.done_file, False, error=f"写入 hosts 被系统拒绝：{exc}")
        return 3
    except Exception as exc:
        _log.exception("提权操作失败")
        _write_done(args.done_file, False, error=f"{type(exc).__name__}: {exc}")
        return 1
    _write_done(args.done_file, False, error="未知操作")
    return 1


# ---------------- GUI ----------------

def _set_app_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.{APP_VERSION}")
    except Exception:
        pass


def _install_excepthook() -> None:
    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        _log.error("未捕获异常:\n%s", text)
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:
                box = QMessageBox(
                    QMessageBox.Critical,
                    f"{APP_NAME} 出错了",
                    f"程序遇到一个问题，已记录日志：\n{data_dir() / 'app.log'}\n\n{exc_type.__name__}: {exc}",
                )
                box.addButton("我知道了", QMessageBox.AcceptRole)
                box.exec()
        except Exception:
            pass

    sys.excepthook = hook


def _run_gui() -> int:
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.config import resource_path
    from app.theme import QSS
    from app.ui_main import MainWindow

    _set_app_id()
    _install_excepthook()

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ID)
    app.setQuitOnLastWindowClosed(False)  # 关闭窗口后驻留系统托盘
    icon_file = resource_path("resources/app.ico")
    if icon_file.exists():
        app.setWindowIcon(QIcon(str(icon_file)))
    app.setStyleSheet(QSS)

    win = MainWindow()
    win.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--apply-hosts", metavar="PAYLOAD", help=argparse.SUPPRESS)
    parser.add_argument("--restore-hosts", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--done-file", metavar="PATH", help=argparse.SUPPRESS)
    args, _unknown = parser.parse_known_args(argv)

    if args.apply_hosts or args.restore_hosts:
        return _run_elevated_helper(args)
    return _run_gui()


if __name__ == "__main__":
    sys.exit(main())
