"""主界面。"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app import hosts_manager, ip_probe, latency, netcore, uninstaller, url_parser
from app.config import APP_NAME, APP_VERSION, data_dir, resource_path, settings
from app.downloader import DownloadTask, fmt_bytes, fmt_eta, fmt_speed
from app.url_parser import Asset, ResolveError, ResolveResult

_log = logging.getLogger(__name__)

STATUS_COLORS = {
    "已生效": ("#16a34a", True),
    "待写入": ("#d97706", False),
    "直连失败": ("#dc2626", False),
    "沿用上次": ("#d97706", False),
    "未优化": ("#98a2b3", False),
    "未知": ("#98a2b3", False),
}


class ElidedLabel(QLabel):
    """超长文本自动中间省略，悬停显示完整内容。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(20)
        self.setToolTip(text)
        self._apply()

    def setFullText(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._apply()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        fm = self.fontMetrics()
        self.setText(fm.elidedText(self._full, Qt.ElideMiddle, max(20, self.width() - 2)))


class Signals(QObject):
    probe_done = Signal(str, object)          # domain, DomainOutcome
    probe_all_done = Signal(object)           # dict[domain, DomainOutcome]
    diagnose_done = Signal(object)            # dict
    resolve_done = Signal(object, str)        # ResolveResult | None, error
    hosts_done = Signal(str, bool, str)       # action, ok, message
    task_updated = Signal(object)             # DownloadTask
    health_done = Signal(str, object)         # ip, ProbeResult（hosts 线路健康检查结果）
    auto_recover_done = Signal(object)        # DomainOutcome（重新优选 github.com 结果）
    speed_done = Signal(str, object)          # phase(before/after), list[latency.PingResult]
    speed_status = Signal(str)                # 测速进度提示文本


# ---------------- 附件选择对话框 ----------------

class AssetDialog(QDialog):
    def __init__(self, res: ResolveResult, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择要下载的文件")
        self.resize(620, 460)
        self._rows: list[tuple[QCheckBox, Asset]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        title = QLabel(res.title)
        title.setStyleSheet("font-size:15px; font-weight:700;")
        root.addWidget(title)
        sub = QLabel(res.note or "选择需要的文件：")
        sub.setObjectName("Hint")
        root.addWidget(sub)

        self.listw = QListWidget()
        has_assets = any(a.kind == "asset" for a in res.assets)
        for a in res.assets:
            item = QListWidgetItem(self.listw)
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(8, 7, 10, 7)
            hl.setSpacing(8)
            cb = QCheckBox(a.name)
            cb.setToolTip(a.url)
            if a.kind == "source":
                cb.setChecked(not has_assets)
            else:
                cb.toggled.connect(self._update_count)
            hl.addWidget(cb, 1)
            size_txt = fmt_bytes(a.size) if a.size > 0 else "源码打包"
            size_lb = QLabel(size_txt)
            size_lb.setObjectName("Hint")
            size_lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            hl.addWidget(size_lb)
            item.setSizeHint(QSize(10, row.sizeHint().height() + 2))
            self.listw.setItemWidget(item, row)
            self._rows.append((cb, a))
            if a.kind == "source":
                cb.toggled.connect(self._update_count)
        root.addWidget(self.listw, 1)

        btns = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.setObjectName("Small")
        btn_all.clicked.connect(self._select_all)
        btns.addWidget(btn_all)
        btns.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)
        self.btn_ok = QPushButton("下载所选")
        self.btn_ok.setObjectName("Primary")
        self.btn_ok.clicked.connect(self.accept)
        btns.addWidget(self.btn_ok)
        root.addLayout(btns)
        self._update_count()

    def _select_all(self) -> None:
        all_checked = all(cb.isChecked() for cb, _ in self._rows)
        for cb, _ in self._rows:
            cb.setChecked(not all_checked)

    def _update_count(self) -> None:
        n = sum(1 for cb, _ in self._rows if cb.isChecked())
        self.btn_ok.setText(f"下载所选（{n}）" if n else "下载所选")
        self.btn_ok.setEnabled(n > 0)

    def selected_assets(self) -> list[Asset]:
        return [a for cb, a in self._rows if cb.isChecked()]


# ---------------- 下载任务卡片 ----------------

class TaskCard(QFrame):
    def __init__(self, task: DownloadTask, win: "MainWindow") -> None:
        super().__init__()
        self.task = task
        self.win = win
        self.setObjectName("TaskCard")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 12, 10)
        root.setSpacing(6)

        self.name_lb = ElidedLabel(task.filename or task.url)
        self.name_lb.setObjectName("TaskName")
        root.addWidget(self.name_lb)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        row2.addWidget(self.bar, 1)
        self.pct_lb = QLabel("0%")
        self.pct_lb.setObjectName("Hint")
        self.pct_lb.setFixedWidth(52)
        self.pct_lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row2.addWidget(self.pct_lb)
        root.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(6)
        self.status_lb = ElidedLabel("等待开始")
        self.status_lb.setObjectName("TaskStatus")
        row3.addWidget(self.status_lb, 1)
        self.btn_toggle = QPushButton("暂停")
        self.btn_toggle.setObjectName("Small")
        self.btn_toggle.setFixedHeight(28)
        self.btn_toggle.clicked.connect(self._on_toggle)
        row3.addWidget(self.btn_toggle)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.setObjectName("Small")
        self.btn_open.setFixedHeight(28)
        self.btn_open.clicked.connect(self._on_open)
        row3.addWidget(self.btn_open)
        self.btn_remove = QPushButton("取消")
        self.btn_remove.setObjectName("Danger")
        self.btn_remove.setFixedHeight(28)
        self.btn_remove.clicked.connect(self._on_remove)
        row3.addWidget(self.btn_remove)
        root.addLayout(row3)

        self.update_from(task)

    def _set_bar_style(self, name: str) -> None:
        if self.bar.objectName() == name:
            return
        self.bar.setObjectName(name)
        self.bar.style().unpolish(self.bar)
        self.bar.style().polish(self.bar)

    def _set_status_style(self, name: str) -> None:
        if self.status_lb.objectName() == name:
            return
        self.status_lb.setObjectName(name)
        self.status_lb.style().unpolish(self.status_lb)
        self.status_lb.style().polish(self.status_lb)

    def update_from(self, t: DownloadTask) -> None:
        if t.filename and self.name_lb._full != t.filename:
            self.name_lb.setFullText(t.filename)
        st = t.state
        if st in ("queued", "connecting"):
            self.bar.setRange(0, 1000)
            self.bar.setValue(0)
            self._set_bar_style("")
            self.pct_lb.setText("…")
            self.status_lb.setFullText("正在解析文件信息…")
            self._set_status_style("TaskStatus")
            self.btn_toggle.setText("暂停")
            self.btn_toggle.setVisible(True)
            self.btn_open.setVisible(False)
            self.btn_remove.setText("取消")
        elif st in ("downloading", "paused"):
            if t.total > 0:
                pct = int(min(1.0, t.downloaded / t.total) * 1000)
                self.bar.setRange(0, 1000)
                self.bar.setValue(pct)
                self.pct_lb.setText(f"{pct / 10:.0f}%")
            else:
                self.bar.setRange(0, 0)
                self.pct_lb.setText("…")
            self._set_bar_style("")
            if st == "paused":
                txt = f"已暂停 · {fmt_bytes(t.downloaded)}"
                if t.total > 0:
                    txt += f" / {fmt_bytes(t.total)}"
                self.status_lb.setFullText(txt)
                self.btn_toggle.setText("继续")
            else:
                txt = f"{fmt_speed(t.speed)} · {fmt_bytes(t.downloaded)}"
                if t.total > 0:
                    txt += f" / {fmt_bytes(t.total)}"
                if t.eta > 0:
                    txt += f" · 剩余 {fmt_eta(t.eta)}"
                self.status_lb.setFullText(txt)
                self.btn_toggle.setText("暂停")
            self._set_status_style("TaskStatus")
            self.btn_toggle.setVisible(True)
            self.btn_open.setVisible(False)
            self.btn_remove.setText("取消")
        elif st == "done":
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000)
            self._set_bar_style("Done")
            self.pct_lb.setText("100%")
            self.status_lb.setFullText(f"已完成 · {fmt_bytes(t.total)} · 已保存到 {t.final_path}")
            self._set_status_style("TaskDone")
            self.btn_toggle.setVisible(False)
            self.btn_open.setVisible(True)
            self.btn_open.setText("打开文件")
            self.btn_remove.setText("移除")
        elif st == "error":
            self.bar.setRange(0, 1000)
            self.bar.setValue(0 if t.total <= 0 else int(min(1.0, t.downloaded / t.total) * 1000))
            self._set_bar_style("Err")
            self.pct_lb.setText("失败")
            self.status_lb.setFullText(f"下载失败：{t.error}")
            self._set_status_style("TaskError")
            self.btn_toggle.setText("重试")
            self.btn_toggle.setVisible(True)
            self.btn_open.setVisible(False)
            self.btn_remove.setText("移除")
        else:
            self.status_lb.setFullText(t.state)
            self._set_status_style("TaskStatus")

    def _on_toggle(self) -> None:
        t = self.task
        if t.state in ("downloading", "connecting", "queued"):
            t.pause()
        elif t.state in ("paused", "error"):
            if not t.filename:
                self.name_lb.setFullText(t.url)
            t.resume()

    def _on_open(self) -> None:
        t = self.task
        try:
            if t.state == "done" and t.final_path and t.final_path.exists():
                os.startfile(str(t.final_path))  # noqa: S606
            else:
                d = Path(settings.get("download_dir"))
                d.mkdir(parents=True, exist_ok=True)
                os.startfile(str(d))  # noqa: S606
        except Exception as exc:
            QMessageBox.warning(self, "打不开", f"无法打开：{exc}")

    def _on_remove(self) -> None:
        self.win.remove_task(self.task)


# ---------------- 主窗口 ----------------

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1080, 960)
        self.setMinimumSize(960, 780)
        icon_file = resource_path("resources/app.ico")
        if icon_file.exists():
            self.setWindowIcon(QIcon(str(icon_file)))

        self.signals = Signals()
        self.signals.probe_done.connect(self._on_probe_done)
        self.signals.probe_all_done.connect(self._on_probe_all_done)
        self.signals.diagnose_done.connect(self._on_diagnose_done)
        self.signals.resolve_done.connect(self._on_resolve_done)
        self.signals.hosts_done.connect(self._on_hosts_done)
        self.signals.task_updated.connect(self._on_task_update)
        self.signals.health_done.connect(self._on_health_done)
        self.signals.auto_recover_done.connect(self._on_auto_recover_done)
        self.signals.speed_done.connect(self._on_speed_done)
        self.signals.speed_status.connect(self._on_speed_status)

        # 线路健康守护：hosts 里的优选 IP 常会过一段时间失效，定时检查并自动切换
        self._health_busy = False
        self._health_fails = 0
        self._recovering = False
        self._recover_note = ""
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(30_000)
        self._health_timer.timeout.connect(self._on_health_tick)

        self.cache = ip_probe.get_cache()
        netcore.set_ip_resolver(self.cache.as_resolver())

        self._probing = False
        self._hosts_busy = False
        self._pending_action = ""
        self._pending_done_file: Path | None = None
        self._pending_deadline = 0.0
        self._done_timer = QTimer(self)
        self._done_timer.setInterval(300)
        self._done_timer.timeout.connect(self._poll_done_file)

        self.cards: dict[str, TaskCard] = {}
        self._outcomes: dict = {}
        self._kept_domains: set[str] = set()
        self._rows: dict[str, int] = {}
        self._summary_mode = "idle"
        self._quitting = False
        self._uninstall_pending = False
        self.tray: QSystemTrayIcon | None = None
        self._tray_available = False

        # 网站测速状态
        self._speed_before: dict[str, latency.PingResult] = {}
        self._speed_after: dict[str, latency.PingResult] = {}
        self._speed_labels: dict[str, str] = {}
        self._speed_rows: dict[str, int] = {}
        self._speed_order: list[str] = []
        self._speed_busy = False
        self._speed_before_ts = 0.0
        self._auto_speed_after = False

        self._build_ui()
        self._build_tray()
        self._load_state()

        # 启动后台诊断（现状 + 系统 DNS）与线路健康守护
        self._spawn(self._diagnose_thread, "diagnose")
        self._health_timer.start()

    # ---------- 界面搭建 ----------

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("Central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶栏
        header = QWidget()
        header.setObjectName("Header")
        header.setFixedHeight(64)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(20, 0, 20, 0)
        hl.setSpacing(12)
        png = resource_path("resources/app.png")
        if png.exists():
            ico_lb = QLabel()
            ico_lb.setPixmap(QPixmap(str(png)).scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            hl.addWidget(ico_lb)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        t1 = QLabel(APP_NAME)
        t1.setObjectName("AppTitle")
        t2 = QLabel("直连 GitHub · 优选 IP · 多线程下载")
        t2.setObjectName("AppSub")
        title_box.addWidget(t1)
        title_box.addWidget(t2)
        hl.addLayout(title_box)
        hl.addStretch(1)
        self.chip = QLabel("正在检测直连状态…")
        self.chip.setObjectName("Chip")
        hl.addWidget(self.chip)
        root.addWidget(header)

        body_host = QWidget()
        body = QVBoxLayout(body_host)
        body.setContentsMargins(18, 14, 18, 10)
        body.setSpacing(12)
        body_scroll = QScrollArea()
        body_scroll.setWidgetResizable(True)
        body_scroll.setWidget(body_host)
        root.addWidget(body_scroll, 1)

        body.addWidget(self._build_accel_card())
        body.addWidget(self._build_speed_card())

        # ---- 下载卡片 ----
        card2 = QFrame()
        card2.setObjectName("Card")
        card2.setMinimumHeight(250)
        c2 = QVBoxLayout(card2)
        c2.setContentsMargins(16, 14, 16, 14)
        c2.setSpacing(10)

        top2 = QHBoxLayout()
        top2.setSpacing(10)
        tt2 = QLabel("下载")
        tt2.setObjectName("CardTitle")
        top2.addWidget(tt2)
        td2 = QLabel("粘贴 GitHub 链接或 owner/repo 仓库名，自动直连多线程下载")
        td2.setObjectName("CardDesc")
        top2.addWidget(td2)
        top2.addStretch(1)
        c2.addLayout(top2)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("例如：https://github.com/owner/repo/releases/…  或  owner/repo")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setMinimumHeight(38)
        self.url_edit.returnPressed.connect(self._on_download_clicked)
        url_row.addWidget(self.url_edit, 1)
        self.btn_dl = QPushButton("解析并下载")
        self.btn_dl.setObjectName("Primary")
        self.btn_dl.setMinimumHeight(38)
        self.btn_dl.setFixedWidth(118)
        self.btn_dl.clicked.connect(self._on_download_clicked)
        url_row.addWidget(self.btn_dl)
        c2.addLayout(url_row)

        self.tip_lb = QLabel("")
        self.tip_lb.setObjectName("ErrorTip")
        self.tip_lb.setVisible(False)
        c2.addWidget(self.tip_lb)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        lb_dir = QLabel("保存到")
        lb_dir.setObjectName("Hint")
        dir_row.addWidget(lb_dir)
        self.dir_lb = ElidedLabel("")
        self.dir_lb.setObjectName("DirPath")
        dir_row.addWidget(self.dir_lb, 1)
        btn_chg = QPushButton("更改")
        btn_chg.setObjectName("Small")
        btn_chg.setFixedHeight(28)
        btn_chg.clicked.connect(self._on_change_dir)
        dir_row.addWidget(btn_chg)
        btn_odir = QPushButton("打开目录")
        btn_odir.setObjectName("Small")
        btn_odir.setFixedHeight(28)
        btn_odir.clicked.connect(self._on_open_dir)
        dir_row.addWidget(btn_odir)
        c2.addLayout(dir_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tasks_host = QWidget()
        self.tasks_lay = QVBoxLayout(self.tasks_host)
        self.tasks_lay.setContentsMargins(0, 2, 4, 2)
        self.tasks_lay.setSpacing(8)
        self.empty_hint = QLabel("还没有下载任务 · 粘贴链接或仓库名开始下载")
        self.empty_hint.setObjectName("Hint")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setMinimumHeight(70)
        self.tasks_lay.addWidget(self.empty_hint)
        self.tasks_lay.addStretch(1)
        self.scroll.setWidget(self.tasks_host)
        c2.addWidget(self.scroll, 1)

        body.addWidget(card2, 1)

        # ---- 底栏 ----
        footer = QHBoxLayout()
        footer.setSpacing(8)
        lb_th = QLabel("下载线程")
        lb_th.setObjectName("Hint")
        footer.addWidget(lb_th)
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 16)
        self.spin_threads.setValue(int(settings.get("threads")))
        self.spin_threads.setToolTip("同时对每个文件建立的连接数（1~16），新任务生效")
        footer.addWidget(self.spin_threads)
        hint = QLabel("全程直连，忽略系统代理与代理环境变量 · 写入 hosts 才会影响浏览器的 GitHub 访问")
        hint.setObjectName("Hint")
        footer.addWidget(hint)
        footer.addStretch(1)
        ver = QLabel(f"v{APP_VERSION}")
        ver.setObjectName("Hint")
        footer.addWidget(ver)
        self.btn_uninstall = QPushButton("卸载程序")
        self.btn_uninstall.setObjectName("Danger")
        self.btn_uninstall.setFixedHeight(28)
        self.btn_uninstall.setToolTip("停止加速并删除本程序文件（需二次确认）")
        self.btn_uninstall.setEnabled(uninstaller.installed_app_dir() is not None)
        self.btn_uninstall.clicked.connect(self._on_uninstall_clicked)
        footer.addWidget(self.btn_uninstall)
        body.addLayout(footer)

    def _build_tray(self) -> None:
        """系统托盘图标（任务栏右下角通知区域），关闭窗口后驻留后台。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_available = False
            return
        icon_file = resource_path("resources/app.ico")
        icon = QIcon(str(icon_file)) if icon_file.exists() else self.style().standardIcon(QStyle.SP_ComputerIcon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(f"{APP_NAME} {APP_VERSION}")
        menu = QMenu()
        act_show = menu.addAction("显示主界面")
        act_show.triggered.connect(self._show_from_tray)
        self._tray_accel = menu.addAction("一键加速 / 重新优选")
        self._tray_accel.triggered.connect(self._on_tray_accel)
        self._tray_restore = menu.addAction("停止加速")
        self._tray_restore.triggered.connect(self._on_tray_restore)
        menu.addSeparator()
        self._tray_uninstall = menu.addAction("卸载程序…")
        self._tray_uninstall.triggered.connect(self._on_uninstall_clicked)
        self._tray_uninstall.setEnabled(uninstaller.installed_app_dir() is not None)
        act_quit = menu.addAction("退出（保留加速）")
        act_quit.triggered.connect(self._quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        self._tray_available = True

    def _update_tray_state(self, text: str) -> None:
        self.tray.setToolTip(f"{APP_NAME} {APP_VERSION}\n{text}")
        if getattr(self, "_tray_restore", None) is not None:
            self._tray_restore.setEnabled(bool(hosts_manager.current_mapping()) or hosts_manager.has_managed_block())

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_tray_accel(self) -> None:
        self._show_from_tray()
        self._on_accel_clicked()

    def _on_tray_restore(self) -> None:
        self._on_restore_clicked()

    def _quit_app(self) -> None:
        """真正退出，保留 hosts 加速（与卸载区分）。"""
        self._quitting = True
        self._health_timer.stop()
        self._done_timer.stop()
        for c in self.cards.values():
            if c.task.active:
                c.task.pause()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()

    def _build_accel_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        t = QLabel("访问加速")
        t.setObjectName("CardTitle")
        top.addWidget(t)
        d = QLabel("优选 GitHub 各域名最快 IP 并写入 hosts（只改动本程序管理的区块，可随时「停止加速」恢复）")
        d.setObjectName("CardDesc")
        top.addWidget(d)
        top.addStretch(1)
        self.btn_restore = QPushButton("停止加速")
        self.btn_restore.setFixedHeight(34)
        self.btn_restore.setMinimumWidth(92)
        self.btn_restore.setToolTip("移除 hosts 中本程序的加速记录并刷新 DNS，恢复系统默认解析（不影响本程序下载器内的直连加速）")
        self.btn_restore.setEnabled(False)  # 未开启加速时不可点；读取 hosts 状态后更新
        self.btn_restore.clicked.connect(self._on_restore_clicked)
        top.addWidget(self.btn_restore)
        self.btn_accel = QPushButton("一键加速")
        self.btn_accel.setObjectName("Primary")
        self.btn_accel.setFixedHeight(34)
        self.btn_accel.setMinimumWidth(108)
        self.btn_accel.clicked.connect(self._on_accel_clicked)
        top.addWidget(self.btn_accel)
        lay.addLayout(top)

        self.summary = QLabel("正在读取当前网络状态…")
        self.summary.setObjectName("Summary")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        self.table = QTableWidget(len(ip_probe.CORE_DOMAINS), 5)
        self.table.setHorizontalHeaderLabels(["域名", "系统 DNS", "优选 IP", "延迟", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setShowGrid(False)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, w in ((1, 170), (2, 170), (3, 80), (4, 110)):
            hh.setSectionResizeMode(col, QHeaderView.Fixed)
            self.table.setColumnWidth(col, w)
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for i, dom in enumerate(ip_probe.CORE_DOMAINS):
            self._rows[dom] = i
            self.table.setRowHeight(i, 30)
            item = QTableWidgetItem(dom)
            item.setToolTip(dom)
            self.table.setItem(i, 0, item)
            for col in range(1, 5):
                self.table.setItem(i, col, QTableWidgetItem("—"))
        self.table.setFixedHeight(34 + 30 * len(ip_probe.CORE_DOMAINS) + 4)
        lay.addWidget(self.table)
        return card

    # ---------- 网站测速 ----------

    def _build_speed_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        t = QLabel("网站测速")
        t.setObjectName("CardTitle")
        top.addWidget(t)
        d = QLabel("测访问网站的真实延迟（DNS/TCP/TLS/响应），加速前后自动对比")
        d.setObjectName("CardDesc")
        top.addWidget(d)
        top.addStretch(1)
        self.btn_speed = QPushButton("测速")
        self.btn_speed.setFixedHeight(32)
        self.btn_speed.setMinimumWidth(96)
        self.btn_speed.setToolTip("未开启加速时测「加速前」；开启加速后测「加速后」并自动与加速前对比")
        self.btn_speed.clicked.connect(self._on_speed_clicked)
        top.addWidget(self.btn_speed)
        lay.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.speed_input = QLineEdit()
        self.speed_input.setPlaceholderText("可选：测其它网站（域名或网址，如 https://www.baidu.com），留空只测上方 GitHub 域名")
        self.speed_input.returnPressed.connect(self._on_speed_clicked)
        row.addWidget(self.speed_input, 1)
        btn_clear = QPushButton("清空对比")
        btn_clear.setObjectName("Small")
        btn_clear.setFixedHeight(28)
        btn_clear.clicked.connect(self._clear_speed)
        row.addWidget(btn_clear)
        lay.addLayout(row)

        self.speed_summary = QLabel("尚未测速 · 点「一键加速」会先测加速前、再测加速后并自动对比")
        self.speed_summary.setObjectName("Summary")
        self.speed_summary.setWordWrap(True)
        lay.addWidget(self.speed_summary)

        self.speed_table = QTableWidget(0, 5)
        self.speed_table.setHorizontalHeaderLabels(["域名 / 网站", "加速前", "加速后", "变化", "状态 / 连接耗时"])
        self.speed_table.verticalHeader().setVisible(False)
        self.speed_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.speed_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.speed_table.setFocusPolicy(Qt.NoFocus)
        self.speed_table.setShowGrid(False)
        self.speed_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh = self.speed_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, w in ((1, 100), (2, 100), (3, 150), (4, 175)):
            hh.setSectionResizeMode(col, QHeaderView.Fixed)
            self.speed_table.setColumnWidth(col, w)
        hh.setHighlightSections(False)
        for dom in ip_probe.CORE_DOMAINS:
            key, _, _, _, _ = latency.normalize(dom)
            self._ensure_speed_row(key, dom)
        self._fit_speed_table()
        lay.addWidget(self.speed_table)
        return card

    def _ensure_speed_row(self, key: str, label: str) -> int:
        row = self._speed_rows.get(key)
        if row is not None:
            return row
        row = self.speed_table.rowCount()
        self.speed_table.insertRow(row)
        self.speed_table.setRowHeight(row, 26)
        item = QTableWidgetItem(label)
        item.setToolTip(label)
        self.speed_table.setItem(row, 0, item)
        for col in range(1, 5):
            self.speed_table.setItem(row, col, QTableWidgetItem("—"))
        self._speed_rows[key] = row
        self._speed_labels[key] = label
        self._speed_order.append(key)
        self._fit_speed_table()
        return row

    def _fit_speed_table(self) -> None:
        visible_rows = min(max(len(self._speed_rows), 1), 9)
        vscroll = Qt.ScrollBarAsNeeded if len(self._speed_rows) > 9 else Qt.ScrollBarAlwaysOff
        self.speed_table.setVerticalScrollBarPolicy(vscroll)
        self.speed_table.setFixedHeight(34 + visible_rows * 26 + 4)

    @staticmethod
    def _fmt_ms(val: float) -> str:
        return f"{val:.0f} ms"

    def _cell_result(self, r: latency.PingResult | None) -> QTableWidgetItem:
        if r is None:
            return QTableWidgetItem("—")
        if not r.ok:
            it = QTableWidgetItem("失败")
            it.setForeground(QColor("#dc2626"))
        else:
            it = QTableWidgetItem(self._fmt_ms(r.total_ms))
            it.setForeground(QColor("#1f2430"))
        tip = (
            f"网址：{r.url}\n实际 IP：{r.ip or '—'}（{r.status}）\n"
            f"DNS：{r.dns_ms:.0f} ms · TCP：{r.tcp_ms:.0f} ms · TLS：{r.tls_ms:.0f} ms · 首字节：{r.ttfb_ms:.0f} ms\n"
            f"访问总延迟：{r.total_ms:.0f} ms" + (f"\n错误：{r.error}" if r.error else "")
        )
        it.setToolTip(tip)
        return it

    def _refresh_speed_row(self, key: str) -> None:
        row = self._speed_rows.get(key)
        if row is None:
            return
        b = self._speed_before.get(key)
        a = self._speed_after.get(key)
        self.speed_table.setItem(row, 1, self._cell_result(b))
        self.speed_table.setItem(row, 2, self._cell_result(a))

        diff_it = QTableWidgetItem("—")
        if b and a and b.ok and a.ok and b.total_ms > 0:
            diff = a.total_ms - b.total_ms
            pct = diff / b.total_ms * 100
            if diff < -5:
                diff_it = QTableWidgetItem(f"↓ {abs(diff):.0f} ms（快 {abs(pct):.0f}%）")
                diff_it.setForeground(QColor("#16a34a"))
            elif diff > 5:
                diff_it = QTableWidgetItem(f"↑ {diff:.0f} ms（慢 {pct:.0f}%）")
                diff_it.setForeground(QColor("#d97706"))
            else:
                diff_it = QTableWidgetItem("基本持平")
                diff_it.setForeground(QColor("#6b7280"))
        self.speed_table.setItem(row, 3, diff_it)

        cur = a or b
        if cur is None:
            st = QTableWidgetItem("—")
        elif cur.ok:
            conn_ms = cur.tcp_ms + cur.tls_ms
            st = QTableWidgetItem(f"{cur.status} · 连接 {conn_ms:.0f} ms")
            st.setForeground(QColor("#16a34a") if cur.status < 400 else QColor("#6b7280"))
            st.setToolTip(f"HTTP {cur.status}，IP {cur.ip}（状态码 4xx 也代表网络已连通）")
        else:
            st = QTableWidgetItem(cur.error or "失败")
            st.setForeground(QColor("#dc2626"))
        self.speed_table.setItem(row, 4, st)

    def _refresh_speed_summary(self) -> None:
        pairs = [
            (self._speed_before[k], self._speed_after[k])
            for k in self._speed_order
            if k in self._speed_before and k in self._speed_after
            and self._speed_before[k].ok and self._speed_after[k].ok
        ]
        if pairs:
            avg_b = sum(b.total_ms for b, _ in pairs) / len(pairs)
            avg_a = sum(a.total_ms for _, a in pairs) / len(pairs)
            diff = avg_b - avg_a
            if diff > 0:
                txt = f"对比（{len(pairs)} 个域名）：加速前平均 {avg_b:.0f} ms → 加速后平均 {avg_a:.0f} ms，平均降低 {diff:.0f} ms（快 {diff / avg_b * 100:.0f}%）"
                obj = "SummaryOk"
            else:
                txt = f"对比（{len(pairs)} 个域名）：加速前平均 {avg_b:.0f} ms → 加速后平均 {avg_a:.0f} ms（当前线路未变慢或略慢 {abs(diff):.0f} ms）"
                obj = "Summary"
            self.speed_summary.setText(txt)
            self.speed_summary.setObjectName(obj)
            self._restyle(self.speed_summary)
            return
        vals = list(self._speed_before.values())
        tag = "加速前"
        if not vals:
            vals = list(self._speed_after.values())
            tag = "加速后"
        ok_vals = [v for v in vals if v.ok]
        if ok_vals:
            avg = sum(v.total_ms for v in ok_vals) / len(ok_vals)
            self.speed_summary.setText(f"{tag}测速完成：{len(ok_vals)}/{len(vals)} 个网站可连通，平均延迟 {avg:.0f} ms")
        else:
            self.speed_summary.setText(f"{tag}测速完成：本次未测到可用连接，请检查网络后再试")
        self.speed_summary.setObjectName("Summary")
        self._restyle(self.speed_summary)

    def _clear_speed(self) -> None:
        self._speed_before.clear()
        self._speed_after.clear()
        self._speed_before_ts = 0.0
        for key in list(self._speed_rows):
            self._refresh_speed_row(key)
        self.speed_summary.setText("已清空测速记录 · 点「测速」手动测量，或点「一键加速」自动对比")
        self.speed_summary.setObjectName("Summary")
        self._restyle(self.speed_summary)

    def _on_speed_clicked(self) -> None:
        if self._speed_busy:
            return
        if self._probing or self._hosts_busy:
            QMessageBox.information(self, "请稍候", "加速/写入 hosts 正在进行中，完成后即可测速。")
            return
        phase = "after" if hosts_manager.current_mapping() else "before"
        self._start_speed_test(phase, include_custom=True)

    def _start_speed_test(self, phase: str, include_custom: bool = True) -> None:
        if self._speed_busy:
            return
        targets = list(ip_probe.CORE_DOMAINS)
        if include_custom:
            extra = self.speed_input.text().strip()
            if extra:
                k, lbl, host, _, _ = latency.normalize(extra)
                if not host:
                    QMessageBox.warning(self, "网址无效", f"无法识别网站地址：{extra}")
                    return
                self._ensure_speed_row(k, lbl)
                if k not in [latency.normalize(t)[0] for t in targets]:
                    targets.append(extra)
        self._speed_busy = True
        self.btn_speed.setEnabled(False)
        self.btn_speed.setText("测速中…")
        tip = "正在测量加速后延迟…" if phase == "after" else "正在测量当前（加速前）网站延迟…"
        self.speed_summary.setText(tip + "（并发测量，约 5 秒内完成）")
        self.speed_summary.setObjectName("Summary")
        self._restyle(self.speed_summary)
        self._spawn(lambda: self._speed_worker(phase, targets), "speedtest")

    def _speed_worker(self, phase: str, targets: list[str]) -> None:
        try:
            results = latency.measure_many(targets, timeout=6.0)
        except Exception as exc:
            _log.warning("测速异常: %s", exc)
            results = []
        self.signals.speed_done.emit(phase, results)

    def _on_speed_status(self, text: str) -> None:
        self.speed_summary.setText(text)
        self.speed_summary.setObjectName("Summary")
        self._restyle(self.speed_summary)

    def _on_speed_done(self, phase: str, results: list) -> None:
        self._speed_busy = False
        self.btn_speed.setEnabled(True)
        self.btn_speed.setText("测速")
        store = self._speed_before if phase == "before" else self._speed_after
        for r in results:
            store[r.key] = r
            self._ensure_speed_row(r.key, r.label)
            self._refresh_speed_row(r.key)
        if phase == "before":
            self._speed_before_ts = time.time()
        self._refresh_speed_summary()

    # ---------- 状态初始化 ----------

    def _load_state(self) -> None:
        self.dir_lb.setFullText(str(settings.get("download_dir")))
        self.spin_threads.valueChanged.connect(lambda v: settings.set("threads", int(v)))
        # 用缓存里的优选 IP 预填表格
        mapping = hosts_manager.current_mapping()
        for dom in ip_probe.CORE_DOMAINS:
            rec = self.cache.get(dom)
            if rec and rec.get("ip"):
                ip = str(rec["ip"])
                lat = f"{float(rec.get('latency_ms', 0)):.0f} ms" if rec.get("latency_ms") else "—"
                status = "已生效" if mapping.get(dom) == ip else "未优化"
                self._set_row(dom, ip=ip, latency=lat, status=status)
            if dom in mapping:
                self._set_row(dom, ip=mapping[dom], status="已生效")
                if self.cache.get(dom) is None or self.cache.best_ip(dom) != mapping[dom]:
                    self._set_row(dom, latency="—")
        if mapping:
            gh = mapping.get("github.com", "")
            rec = self.cache.get("github.com") or {}
            lat = f" · {float(rec.get('latency_ms', 0)):.0f} ms" if rec.get("latency_ms") and rec.get("ip") == gh else ""
            self.summary.setText(
                f"加速中：hosts 中已写入本程序的优选 IP，github.com → {gh}{lat}。可点「重新优选」更新，或点「停止加速」撤销。"
            )
            self.summary.setObjectName("SummaryOk")
            self._restyle(self.summary)
        self.btn_restore.setEnabled(bool(mapping) or hosts_manager.has_managed_block())

    def _set_row(self, dom: str, *, sysdns: str | None = None, ip: str | None = None,
                 latency: str | None = None, status: str | None = None) -> None:
        row = self._rows.get(dom)
        if row is None:
            return
        vals = {"sysdns": (1, sysdns), "ip": (2, ip), "latency": (3, latency), "status": (4, status)}
        for key, (col, val) in vals.items():
            if val is None:
                continue
            item = self.table.item(row, col)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row, col, item)
            item.setText(val)
            if key == "status":
                color, bold = STATUS_COLORS.get(val, ("#6b7280", False))
                item.setForeground(QColor(color))
                f = item.font()
                f.setBold(bold)
                item.setFont(f)
            elif key == "ip" and val not in ("—", ""):
                f = item.font()
                f.setFamily("Consolas")
                item.setFont(f)
            elif key == "latency":
                item.setForeground(QColor("#6b7280"))
            elif key == "sysdns":
                item.setForeground(QColor("#6b7280"))

    def _restyle(self, w: QWidget) -> None:
        w.style().unpolish(w)
        w.style().polish(w)

    def _set_summary(self, text: str, obj: str = "Summary") -> None:
        self.summary.setText(text)
        self.summary.setObjectName(obj)
        self._restyle(self.summary)

    def _set_chip(self, text: str, obj: str = "Chip") -> None:
        self.chip.setText(text)
        self.chip.setObjectName(obj)
        self._restyle(self.chip)
        if self.tray is not None:
            self._update_tray_state(text)

    # ---------- 后台线程工具 ----------

    @staticmethod
    def _spawn(target, name: str = "") -> threading.Thread:
        t = threading.Thread(target=target, name=name or "worker", daemon=True)
        t.start()
        return t

    def _diagnose_thread(self) -> None:
        info: dict = {"gh": None, "api": None, "sysdns": {}}
        try:
            with ThreadPoolExecutor(max_workers=4) as ex:
                f_dom = {d: ex.submit(netcore.system_resolve, d) for d in ip_probe.CORE_DOMAINS}
                f_gh = ex.submit(ip_probe.latency_check, "github.com")
                f_api = ex.submit(ip_probe.latency_check, "api.github.com")
                for d, f in f_dom.items():
                    try:
                        info["sysdns"][d] = f.result(timeout=6)
                    except Exception:
                        info["sysdns"][d] = []
                try:
                    info["gh"] = f_gh.result(timeout=8)
                except Exception:
                    info["gh"] = None
                try:
                    info["api"] = f_api.result(timeout=8)
                except Exception:
                    info["api"] = None
        except Exception as exc:
            _log.warning("诊断失败: %s", exc)
        self.signals.diagnose_done.emit(info)

    def _on_diagnose_done(self, info: dict) -> None:
        for dom, ips in (info.get("sysdns") or {}).items():
            if ips:
                txt = ips[0] + (f"（+{len(ips) - 1}）" if len(ips) > 1 else "")
            else:
                txt = "解析失败"
            self._set_row(dom, sysdns=txt)
        gh = info.get("gh")
        mapping = hosts_manager.current_mapping()
        if gh is not None and gh.ok:
            ms = gh.latency_ms
            row = self._rows.get("github.com")
            if row is not None and self.table.item(row, 4).text() in ("已生效", "沿用上次"):
                self._set_row("github.com", latency=f"{ms:.0f} ms")
            if ms <= 1500:
                self._set_chip(f"直连正常 · {ms:.0f} ms", "ChipOk")
            else:
                self._set_chip(f"访问偏慢 · {ms:.0f} ms", "ChipWarn")
            if not mapping and self._summary_mode == "idle":
                if ms <= 1500:
                    self.summary_mode_idle(
                        "当前通过系统 DNS 访问 github.com 正常。若浏览器打开仍慢，点右侧「一键加速」优选更快 IP 并写入 hosts。",
                        "Summary",
                    )
                else:
                    self.summary_mode_idle(
                        f"当前访问 github.com 需要 {ms:.0f} ms，偏慢。点右侧「一键加速」优选更快 IP 并写入 hosts。",
                        "SummaryWarn",
                    )
        else:
            self._set_chip("访问异常 · 建议一键加速", "ChipWarn")
            if self._summary_mode == "idle":
                self.summary_mode_idle(
                    "当前通过系统 DNS 访问 github.com 失败或超时（常见原因：DNS 被污染到不可用 IP）。点右侧「一键加速」自动找到可用 IP 并写入 hosts。",
                    "SummaryWarn",
                )

    def summary_mode_idle(self, text: str, obj: str) -> None:
        if self._summary_mode != "idle":
            return
        self._set_summary(text, obj)

    # ---------- 一键加速 ----------

    def _on_accel_clicked(self) -> None:
        if self._probing or self._hosts_busy or self._recovering:
            return
        self._health_fails = 0
        self._probing = True
        self._auto_speed_after = True  # 手动开启加速：测加速前基准 → 优选写 hosts → 自动测加速后对比
        self._summary_mode = "probing"
        self.btn_accel.setEnabled(False)
        self.btn_accel.setText("正在优选…")
        self.btn_restore.setEnabled(False)
        self._set_summary("正在测试 GitHub 各域名的最快直连 IP（一般 10~30 秒），完成后会请求管理员权限写入 hosts…", "Summary")
        self._spawn(self._accel_thread, "accel")

    def _accel_thread(self) -> None:
        # 必须在写 hosts 之前测加速前基准，否则系统解析已被 hosts 改变
        if time.time() - self._speed_before_ts > 120:
            self.signals.speed_status.emit("正在测量加速前延迟基准（随后开始优选 IP）…")
            try:
                rs = latency.measure_many(list(ip_probe.CORE_DOMAINS), timeout=5.0)
                self.signals.speed_done.emit("before", rs)
            except Exception as exc:
                _log.warning("加速前测速失败: %s", exc)
        outcomes: dict = {}
        domains = list(ip_probe.CORE_DOMAINS)
        lock = threading.Lock()

        def work(dom: str) -> None:
            try:
                oc = ip_probe.probe_domain(dom)
            except Exception as exc:
                _log.warning("探测 %s 出错: %s", dom, exc)
                oc = ip_probe.DomainOutcome(domain=dom)
            with lock:
                outcomes[dom] = oc
            self.cache.update(oc)
            self.signals.probe_done.emit(dom, oc)

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="accel") as ex:
            list(ex.map(work, domains))
        self.signals.probe_all_done.emit(outcomes)

    def _on_probe_done(self, dom: str, oc) -> None:
        mapping = hosts_manager.current_mapping()
        if oc.best is not None:
            ip = oc.best.ip
            lat = f"{oc.best.latency_ms:.0f} ms"
            if mapping.get(dom) == ip:
                status = "已生效"
            elif mapping:
                status = "待写入"
            else:
                status = "待写入"
            self._set_row(dom, ip=ip, latency=lat, status=status)
        else:
            self._set_row(dom, ip="—", latency="—", status="直连失败")

    def _on_probe_all_done(self, outcomes: dict) -> None:
        self._outcomes = outcomes
        ok_map = {d: oc.best.ip for d, oc in outcomes.items() if getattr(oc, "best", None) is not None}
        # 本次没探到可用 IP 的域名（多为瞬时封锁窗口）：若 hosts 里已有本程序写入的记录则沿用，
        # 避免一次误判把原本生效的线路（如 raw.githubusercontent.com）清掉
        old_map = hosts_manager.current_mapping()
        kept = {d: old_map[d] for d in ip_probe.CORE_DOMAINS if d not in ok_map and d in old_map}
        self._kept_domains = set(kept)
        mapping = {**kept, **ok_map}
        ok_count = len(ok_map)
        if not ok_map or "github.com" not in ok_map:
            self._finish_accel()
            self._set_chip("优选失败", "ChipWarn")
            self._set_summary(
                "没有找到可用的 GitHub IP。可能是当前网络无法直连 GitHub 或临时断网，请检查网络后重试；也可稍后再点一次「一键加速」。",
                "SummaryWarn",
            )
            return
        # 生效的域名保持原状态，未测出的保持失败；准备写 hosts
        info = f"优选完成：{ok_count}/{len(outcomes)} 个域名找到可用 IP"
        if kept:
            info += f"；{'、'.join(sorted(kept))} 本次未探到，沿用上次 hosts 记录"
        self._set_summary(info + "，正在写入 hosts…", "Summary")
        self._apply_hosts_async(mapping, "apply")

    def _finish_accel(self) -> None:
        self._probing = False
        self.btn_accel.setEnabled(True)
        self.btn_accel.setText("重新优选")
        self.btn_restore.setEnabled(bool(hosts_manager.current_mapping()) or hosts_manager.has_managed_block())

    def _on_restore_clicked(self) -> None:
        """「停止加速」：移除 hosts 中本程序的加速记录并刷新 DNS。"""
        if self._probing or self._hosts_busy or self._recovering:
            return
        self._health_fails = 0
        mapping = hosts_manager.current_mapping()
        if not mapping and not hosts_manager.has_managed_block():
            self.btn_restore.setEnabled(False)
            self._set_summary("当前未开启加速（hosts 中没有本程序的加速记录）。", "Summary")
            return
        self._summary_mode = "busy"
        self.btn_restore.setEnabled(False)
        self.btn_accel.setEnabled(False)
        self._set_summary("正在停止加速：移除 hosts 中的加速记录并刷新 DNS…", "Summary")
        self._apply_hosts_async({}, "restore")

    # ---------- hosts 写入（按需提权） ----------

    def _apply_hosts_async(self, mapping: dict[str, str], action: str) -> None:
        self._hosts_busy = True
        self.btn_accel.setEnabled(False)
        if action == "restore":
            self.btn_restore.setEnabled(False)
        # 清掉旧缓存 IP，避免下载器固定到失效 IP（restore 时也清）
        if hosts_manager.is_admin():
            self._spawn(lambda: self._apply_hosts_worker(mapping, action), "hosts")
            return
        # 非管理员：通过提权子进程执行
        ddir = data_dir()
        try:
            args: list[str]
            if action == "apply":
                payload = ddir / "pending_apply.json"
                payload.write_text(json.dumps({"mapping": mapping}, ensure_ascii=False), encoding="utf-8")
                args = ["--apply-hosts", str(payload)]
            else:
                args = ["--restore-hosts"]
            done = ddir / "pending_done.json"
            try:
                done.unlink()
            except FileNotFoundError:
                pass
            self._pending_action = action
            self._pending_done_file = done
            self._pending_deadline = time.time() + 180
            ok = hosts_manager.relaunch_elevated([*args, "--done-file", str(done)])
            if not ok:
                self._on_hosts_done(action, False, "没有获得管理员权限（UAC 被取消或无法启动提权进程）")
                return
            self._done_timer.start()
        except Exception as exc:
            self._on_hosts_done(action, False, f"请求管理员权限失败：{exc}")

    def _apply_hosts_worker(self, mapping: dict[str, str], action: str) -> None:
        try:
            if action == "apply":
                hosts_manager.apply_mapping(mapping)
                hosts_manager.flush_dns()
                self.signals.hosts_done.emit(action, True, "已写入 hosts 并刷新 DNS")
            else:
                hosts_manager.restore_hosts()
                hosts_manager.flush_dns()
                self.signals.hosts_done.emit(action, True, "已停止加速：移除 hosts 中的加速记录并刷新 DNS")
        except PermissionError as exc:
            self.signals.hosts_done.emit(action, False, f"写入 hosts 被拒绝（需要管理员权限）：{exc}")
        except Exception as exc:
            self.signals.hosts_done.emit(action, False, f"修改 hosts 失败：{exc}")

    def _poll_done_file(self) -> None:
        done = self._pending_done_file
        if done is None:
            self._done_timer.stop()
            return
        if done.exists():
            self._done_timer.stop()
            action = self._pending_action or "apply"
            try:
                data = json.loads(done.read_text(encoding="utf-8"))
                ok = bool(data.get("ok"))
                msg = str(data.get("error") or data.get("message") or "")
            except Exception:
                ok, msg = False, "提权子进程返回了无法识别结果"
            if ok and not msg:
                msg = "已写入 hosts 并刷新 DNS" if action == "apply" else "已停止加速：移除 hosts 中的加速记录并刷新 DNS"
            self._pending_done_file = None
            self._on_hosts_done(action, ok, msg)
        elif time.time() > self._pending_deadline:
            self._done_timer.stop()
            action = self._pending_action or "apply"
            self._pending_done_file = None
            self._on_hosts_done(action, False, "等待管理员确认超时（可能取消了 UAC 提示）")

    def _on_hosts_done(self, action: str, ok: bool, msg: str) -> None:
        self._hosts_busy = False
        self._pending_done_file = None
        self.btn_accel.setEnabled(True)
        mapping = hosts_manager.current_mapping()
        if action == "apply":
            self._finish_accel()
            if ok:
                do_speed_after = self._auto_speed_after and not self._recover_note
                self._auto_speed_after = False
                for dom in ip_probe.CORE_DOMAINS:
                    if dom in mapping:
                        oc = self._outcomes.get(dom)
                        if oc is not None and getattr(oc, "best", None) is not None and oc.best.ip == mapping[dom]:
                            self._set_row(dom, ip=mapping[dom], latency=f"{oc.best.latency_ms:.0f} ms", status="已生效")
                        elif dom in self._kept_domains:
                            self._set_row(dom, ip=mapping[dom], latency="—", status="沿用上次")
                        else:
                            self._set_row(dom, ip=mapping[dom], status="已生效")
                    else:
                        row = self._rows.get(dom)
                        if row is not None and self.table.item(row, 4).text() == "待写入":
                            self._set_row(dom, status="未优化")
                gh = mapping.get("github.com", "")
                ms_txt = ""
                oc = self._outcomes.get("github.com")
                if oc is not None and getattr(oc, "best", None) is not None and oc.best.ip == gh:
                    ms_txt = f"（{oc.best.latency_ms:.0f} ms）"
                self._summary_mode = "idle"
                self._health_fails = 0
                if self._recover_note:
                    note = self._recover_note
                    self._recover_note = ""
                    self._set_summary(note + "。已写入 hosts 并刷新 DNS；若浏览器仍打不开请新开标签页。", "SummaryOk")
                else:
                    self._set_summary(
                        f"加速已生效：hosts 中 github.com → {gh}{ms_txt}，其余域名同步优选。浏览器若仍打不开请重启浏览器；点「停止加速」可随时撤销。",
                        "SummaryOk",
                    )
                self._set_chip("已加速 · hosts 生效中", "ChipOk")
                if do_speed_after and not self._speed_busy:
                    self._start_speed_test("after", include_custom=False)
            else:
                self._auto_speed_after = False
                self._recover_note = ""
                self._summary_mode = "idle"
                self._set_summary(f"未能写入 hosts：{msg}", "SummaryWarn")
                self._set_chip("优选完成 · 未写入 hosts", "ChipWarn")
                QMessageBox.information(
                    self,
                    "需要管理员权限",
                    "优选 IP 已完成，但写入系统 hosts 需要管理员权限。\n\n"
                    "两种办法任选其一：\n"
                    "1. 右键本程序 →「以管理员身份运行」，再点一次「一键加速」；\n"
                    "2. 手动把上方表格里的「优选 IP」填到 hosts 文件对应域名后面：\n"
                    f"   {hosts_manager.HOSTS_PATH}\n\n"
                    "提示：即使不写 hosts，本程序里的下载也已经按优选 IP 直连。",
                )
        elif action == "restore":
            self._auto_speed_after = False
            self._summary_mode = "idle"
            self._recover_note = ""
            if ok:
                if self._uninstall_pending:
                    self._finish_uninstall()
                    return
                self._health_fails = 0
                for dom in ip_probe.CORE_DOMAINS:
                    cur = self.table.item(self._rows[dom], 2).text()
                    if cur not in ("—", ""):
                        self._set_row(dom, status="未优化")
                self.btn_accel.setText("一键加速")
                self.btn_restore.setEnabled(False)
                self._set_summary("已停止加速：hosts 中的加速记录已移除，恢复系统默认解析。需要时再点「一键加速」。", "Summary")
                self._set_chip("未加速", "Chip")
                self._spawn(self._diagnose_thread, "diagnose")
            else:
                self._uninstall_pending = False
                self.btn_restore.setEnabled(bool(mapping) or hosts_manager.has_managed_block())
                self._set_summary(f"停止加速失败：{msg}", "SummaryWarn")

    # ---------- 线路健康守护（hosts 中的 IP 失效后自动重新优选并切换） ----------

    def _on_health_tick(self) -> None:
        if self._probing or self._hosts_busy or self._recovering or self._health_busy:
            return
        ip = hosts_manager.current_mapping().get("github.com")
        if not ip:
            self._health_fails = 0
            return
        self._health_busy = True
        self._spawn(lambda: self._health_check_thread(ip), "health")

    def _health_check_thread(self, ip: str) -> None:
        res = ip_probe.check_ip("github.com", ip, 3.0)
        if not res.ok:
            time.sleep(0.6)
            res = ip_probe.check_ip("github.com", ip, 3.0)
        self.signals.health_done.emit(ip, res)

    def _on_health_done(self, ip: str, res) -> None:
        self._health_busy = False
        cur_ip = hosts_manager.current_mapping().get("github.com")
        if not cur_ip or cur_ip != ip:
            return  # hosts 已被手动改过，忽略这次结果
        if res.ok:
            self._health_fails = 0
            self._set_row("github.com", ip=ip, latency=f"{res.latency_ms:.0f} ms", status="已生效")
            return
        self._health_fails += 1
        if self._health_fails < 2:
            # 一次失败先不动作，30 秒后再确认；避免偶发抖动就切换
            _log.info("健康检查失败 1 次（%s）：%s", ip, res.error)
            return
        self._health_fails = 0
        self._recovering = True
        self._set_chip("线路失效 · 正在自动切换…", "ChipWarn")
        self._set_summary(
            f"检测到当前 hosts 中的 github.com 线路（{ip}）已失效，正在重新优选并自动更新 hosts…",
            "SummaryWarn",
        )
        self._spawn(self._auto_recover_thread, "recover")

    def _auto_recover_thread(self) -> None:
        try:
            oc = ip_probe.probe_domain("github.com")
            self.cache.update(oc)
        except Exception as exc:
            _log.warning("自动重新优选失败: %s", exc)
            oc = ip_probe.DomainOutcome(domain="github.com")
        self.signals.auto_recover_done.emit(oc)

    def _on_auto_recover_done(self, oc) -> None:
        self._recovering = False
        mapping = hosts_manager.current_mapping()
        old_ip = mapping.get("github.com")
        if not old_ip:
            return  # 用户已停止加速
        if getattr(oc, "best", None) is None:
            self._set_chip("线路波动 · 请重新优选", "ChipWarn")
            self._set_summary(
                "检测到 hosts 中的 github.com 线路已失效，且自动重新优选暂时没找到可用 IP。请稍后点「重新优选」。",
                "SummaryWarn",
            )
            return
        new_ip = oc.best.ip
        self._outcomes["github.com"] = oc
        self._kept_domains = set()
        self._recover_note = (
            f"原线路已失效，自动切换到 github.com → {new_ip}（{oc.best.latency_ms:.0f} ms）"
            if new_ip != old_ip
            else f"github.com → {new_ip}（{oc.best.latency_ms:.0f} ms）已恢复可用，刷新 hosts 与 DNS"
        )
        new_mapping = {**mapping, "github.com": new_ip}
        self._on_probe_done("github.com", oc)
        self._apply_hosts_async(new_mapping, "apply")

    # ---------- 下载 ----------

    def _show_tip(self, text: str) -> None:
        self.tip_lb.setText(text)
        self.tip_lb.setVisible(bool(text))

    def _on_download_clicked(self) -> None:
        text = self.url_edit.text().strip()
        self._show_tip("")
        if not text:
            self._show_tip("请输入 GitHub 链接或 仓库名（如 owner/repo）")
            return
        try:
            parsed = url_parser.parse_input(text)
        except ResolveError as exc:
            self._show_tip(str(exc))
            return
        if parsed.kind == "file":
            self._add_tasks([Asset(name=parsed.filename, url=parsed.url, kind="file", filename=parsed.filename)])
            self.url_edit.clear()
            return
        # 需要联网解析附件清单
        self.btn_dl.setEnabled(False)
        self.btn_dl.setText("解析中…")

        def work() -> None:
            try:
                res = url_parser.resolve(text)
                self.signals.resolve_done.emit(res, "")
            except ResolveError as exc:
                self.signals.resolve_done.emit(None, str(exc))
            except Exception as exc:
                _log.warning("解析失败: %s", exc)
                self.signals.resolve_done.emit(None, f"解析失败：{exc}")

        self._spawn(work, "resolve")

    def _on_resolve_done(self, res, err: str) -> None:
        self.btn_dl.setEnabled(True)
        self.btn_dl.setText("解析并下载")
        if err or res is None:
            self._show_tip(err or "解析失败")
            return
        if res.kind == "file":
            self._add_tasks([Asset(name=res.filename, url=res.url, kind="file", filename=res.filename)])
            self.url_edit.clear()
            return
        dlg = AssetDialog(res, self)
        if dlg.exec() == QDialog.Accepted:
            chosen = dlg.selected_assets()
            if chosen:
                self._add_tasks(chosen)
                self.url_edit.clear()

    def _add_tasks(self, assets: list[Asset]) -> None:
        dest = Path(str(settings.get("download_dir")))
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self._show_tip(f"保存目录不可用：{dest}（{exc}），请点「更改」换一个目录")
            return
        threads = int(settings.get("threads") or 8)
        for i, a in enumerate(assets):
            fname = a.filename or a.name
            task = DownloadTask(
                url=a.url,
                dest_dir=dest,
                filename=fname,
                threads=threads,
                on_update=self.signals.task_updated.emit,
            )
            card = TaskCard(task, self)
            self.cards[task.id] = card
            self.tasks_lay.insertWidget(self.tasks_lay.count() - 1, card)
            self.empty_hint.setVisible(False)
            # 少量任务错开 120ms 启动，避免同时建连造成瞬时拥塞
            QTimer.singleShot(120 * i, task.start)

    def _on_task_update(self, task: DownloadTask) -> None:
        card = self.cards.get(task.id)
        if card is None:
            return
        if task.state == "canceled":
            self._remove_card(task.id)
            return
        card.update_from(task)

    def remove_task(self, task: DownloadTask) -> None:
        if task.active:
            task.cancel()
        else:
            task.discard()
            self._remove_card(task.id)

    def _remove_card(self, task_id: str) -> None:
        card = self.cards.pop(task_id, None)
        if card is not None:
            self.tasks_lay.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self.empty_hint.setVisible(not self.cards)

    # ---------- 目录 ----------

    def _on_change_dir(self) -> None:
        cur = str(settings.get("download_dir"))
        d = QFileDialog.getExistingDirectory(self, "选择下载保存目录", cur)
        if d:
            settings.set("download_dir", d)
            self.dir_lb.setFullText(d)

    def _on_open_dir(self) -> None:
        try:
            d = Path(str(settings.get("download_dir")))
            d.mkdir(parents=True, exist_ok=True)
            os.startfile(str(d))  # noqa: S606
        except Exception as exc:
            QMessageBox.warning(self, "打不开", f"无法打开目录：{exc}")

    # ---------- 关闭 ----------

    def _on_uninstall_clicked(self) -> None:
        """二次确认后：先停止加速并恢复 hosts，再启动独立清理脚本删除自身文件。"""
        app_dir = uninstaller.installed_app_dir()
        if app_dir is None:
            QMessageBox.information(
                self, "仅打包版支持",
                "当前是源码运行模式，不能自动删除开发目录。\n请使用打包后的 exe 执行卸载。",
            )
            return
        if self._probing or self._hosts_busy or self._uninstall_pending:
            QMessageBox.information(self, "请稍候", "正在进行加速或 hosts 操作，请完成后再卸载。")
            return
        data = data_dir()
        box = QMessageBox(QMessageBox.Warning, "确认卸载 GitHub直连", "", parent=self)
        box.setInformativeText(
            "卸载将执行以下操作：\n"
            "1. 停止加速，移除 hosts 中的加速记录并恢复系统默认解析；\n"
            f"2. 删除程序目录：{app_dir}\n"
            f"3. 删除配置与缓存目录：{data}\n\n"
            "此操作不可恢复，确认继续吗？"
        )
        btn_ok = box.addButton("确认卸载", QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()
        if box.clickedButton() is not btn_ok:
            return
        if hosts_manager.current_mapping() or hosts_manager.has_managed_block():
            self._uninstall_pending = True
            self._apply_hosts_async({}, "restore")
        else:
            self._finish_uninstall()

    def _finish_uninstall(self) -> None:
        self._uninstall_pending = False
        try:
            uninstaller.launch_cleanup()
        except Exception as exc:
            QMessageBox.warning(self, "卸载失败", f"无法启动清理程序：{exc}")
            return
        self._quitting = True
        self._health_timer.stop()
        self._done_timer.stop()
        for c in self.cards.values():
            if c.task.active:
                c.task.pause()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._quitting or not self._tray_available:
            active = [t for t in (c.task for c in self.cards.values()) if t.active]
            for t in active:
                t.pause()
            deadline = time.time() + 1.6
            while time.time() < deadline and any(t.active for t in active):
                time.sleep(0.05)
            if self.tray is not None:
                self.tray.hide()
            super().closeEvent(event)
            return
        # 关闭窗口 = 隐藏到系统托盘，后台继续守护与下载
        event.ignore()
        self.hide()
        if self.tray is not None:
            try:
                self.tray.showMessage(
                    f"{APP_NAME} 已转入后台",
                    "加速与线路守护继续运行。若任务栏右下角未看到图标，请点「^」把本程序设为始终显示。",
                    QSystemTrayIcon.Information,
                    4500,
                )
            except Exception:
                pass
