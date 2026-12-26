"""开发用：启动真实界面并截屏，验证布局与流程。

    python tools/ui_shot.py [输出目录]

会依次截：
    01_initial.png   刚启动（现状诊断后）
    02_download.png  添加一个真实下载任务并等待完成
    03_dialog.png    解析 owner/repo 弹出的附件选择框（若 API 可用）
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.pop("ELECTRON_RUN_AS_NODE", None)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import url_parser  # noqa: E402
from app.config import settings  # noqa: E402
from app.theme import QSS  # noqa: E402
from app.ui_main import MainWindow  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tools"
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)
    win = MainWindow()
    win.show()

    tmpdir = ROOT / "tools" / "_dl_tmp"
    tmpdir.mkdir(exist_ok=True)
    settings.set("download_dir", str(tmpdir))
    win.dir_lb.setFullText(str(tmpdir))

    state = {"step": 0, "t0": time.time()}

    def tick() -> None:
        if state["step"] == 0 and time.time() - state["t0"] > 2.2:
            win.grab().save(str(out / "01_initial.png"))
            # 加一个真实下载任务
            win._add_tasks([
                url_parser.Asset(
                    name="ripgrep-16.0.0-x86_64-pc-windows-msvc.zip",
                    url="https://github.com/BurntSushi/ripgrep/releases/download/16.0.0/ripgrep-16.0.0-x86_64-pc-windows-msvc.zip",
                    filename="ripgrep-16.0.0-x86_64-pc-windows-msvc.zip",
                    kind="file",
                )
            ])
            state["step"] = 1
            state["t1"] = time.time()
        elif state["step"] == 1 and time.time() - state["t1"] > 1.0:
            win.grab().save(str(out / "01b_downloading.png"))
            state["step"] = 2
            state["t2"] = time.time()
        elif state["step"] == 2:
            done = all(c.task.state in ("done", "error") for c in win.cards.values()) and win.cards
            if done or time.time() - state["t2"] > 60:
                for c in win.cards.values():
                    print("TASK:", c.task.state, c.task.error, c.task.total, c.task.final_path)
                win.grab().save(str(out / "02_download.png"))
                state["step"] = 3
                state["t3"] = time.time()
        elif state["step"] == 3 and time.time() - state["t3"] > 0.4:
            # 附件选择框
            try:
                res = url_parser.resolve("BurntSushi/ripgrep")
                from app.ui_main import AssetDialog
                dlg = AssetDialog(res, win)
                dlg.show()
                QTimer.singleShot(500, lambda: (dlg.grab().save(str(out / "03_dialog.png")), dlg.close()))
            except Exception as exc:
                print("dialog skipped:", exc)
            state["step"] = 4
            state["t4"] = time.time()
        elif state["step"] == 4 and time.time() - state["t4"] > 1.2:
            app.quit()

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(150)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
