"""开发用：在临时 hosts 上跑完「一键加速 → 写入 → 停止加速」完整界面流程并截屏。

不会改动真实系统 hosts（把 hosts_manager.HOSTS_PATH 指向临时文件、is_admin 模拟为 True）。

    python tools/ui_flow_test.py [输出目录]
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.pop("ELECTRON_RUN_AS_NODE", None)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import hosts_manager  # noqa: E402
from app.config import settings  # noqa: E402
from app.theme import QSS  # noqa: E402
from app.ui_main import MainWindow  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tools" / "shots"
    out.mkdir(parents=True, exist_ok=True)

    # ---- 测试替身：临时 hosts + 模拟管理员 ----
    tmp_hosts = Path(tempfile.mkdtemp(prefix="ghd_flow_")) / "hosts"
    tmp_hosts.write_text("# 用户原有 hosts\r\n127.0.0.1 localhost\r\n", encoding="gbk")
    hosts_manager.HOSTS_PATH = tmp_hosts
    hosts_manager.is_admin = lambda: True          # type: ignore[assignment]
    hosts_manager.flush_dns = lambda: True         # type: ignore[assignment]
    settings.set("download_dir", str(ROOT / "tools" / "_dl_tmp"))

    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)
    win = MainWindow()
    win.show()

    st = {"step": 0, "t": time.time()}

    def tick() -> None:
        now = time.time()
        if st["step"] == 0 and now - st["t"] > 2.0:
            print("click accel")
            st["step"] = 1
            st["t"] = now
            win._on_accel_clicked()
        elif st["step"] == 1:
            done = not win._probing and not win._hosts_busy and win.btn_accel.isEnabled() and win._outcomes
            if done or now - st["t"] > 110:
                mapping = hosts_manager.current_mapping(tmp_hosts)
                print("accel finished:", done, "mapping:", mapping)
                for dom in ("github.com", "api.github.com", "raw.githubusercontent.com", "codeload.github.com"):
                    row = win._rows[dom]
                    print("   row:", dom, "|", win.table.item(row, 2).text(), "|", win.table.item(row, 3).text(), "|", win.table.item(row, 4).text())
                print("   summary:", win.summary.text())
                win.grab().save(str(out / "05_accel_done.png"))
                st["step"] = 2
                st["t"] = now
                st["mapping"] = mapping
        elif st["step"] == 2 and now - st["t"] > 0.5:
            print("click restore")
            st["step"] = 3
            st["t"] = now
            win._on_restore_clicked()
        elif st["step"] == 3:
            done = not win._hosts_busy and win.btn_restore.isEnabled() and hosts_manager.BEGIN_MARK not in tmp_hosts.read_text(encoding="gbk")
            if done or now - st["t"] > 40:
                print("restore finished:", done, "| summary:", win.summary.text())
                print("hosts now contains block:", hosts_manager.BEGIN_MARK in tmp_hosts.read_text(encoding="gbk"))
                win.grab().save(str(out / "06_restored.png"))
                st["step"] = 4
                st["t"] = now
        elif st["step"] == 4 and now - st["t"] > 1.5:
            app.quit()

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(150)
    app.exec()
    ok = st.get("step") == 4 and bool(st.get("mapping", {}).get("github.com"))
    print("FLOW RESULT:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
