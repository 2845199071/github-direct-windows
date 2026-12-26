"""界面样式表（浅色 · 白卡片 + 蓝色主色 · 大圆角）。"""
from __future__ import annotations

BG = "#eef1f7"
PANEL = "#f7f9fd"
CARD = "#ffffff"
CARD2 = "#f2f5fb"
BORDER = "#dfe4ee"
LINE = "#edf0f6"
TEXT = "#1f2430"
TEXT_SUB = "#6b7280"
FAINT = "#98a2b3"
ACCENT = "#3d7eff"
ACCENT_DEEP = "#2f66d9"
OK = "#16a34a"
OK_BG = "#e8f7ee"
WARN = "#d97706"
WARN_BG = "#fef3e2"
ERR = "#dc2626"
ERR_BG = "#fdecec"
SEL_BG = "#e8f0fe"

QSS = f"""
QMainWindow, QDialog, QMainWindow *, QDialog * {{
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
    color: {TEXT};
}}
/* 托盘/右键菜单交给 Windows 系统调色板绘制，避免全局文字色污染导致深色主题下看不清 */
QMenu, QMenu * {{
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog {{
    background: {BG};
}}
QWidget#Central {{
    background: {BG};
}}
QWidget#Header {{
    background: {PANEL};
    border-bottom: 1px solid {BORDER};
}}
QLabel#AppTitle {{
    font-size: 17px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel#AppSub {{
    color: {TEXT_SUB};
    font-size: 12px;
}}
QFrame#Card {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QLabel#CardTitle {{
    font-size: 14px;
    font-weight: 700;
}}
QLabel#CardDesc {{
    color: {TEXT_SUB};
    font-size: 12px;
}}
QLabel#Summary {{
    color: {TEXT};
    background: {CARD2};
    border-radius: 9px;
    padding: 8px 12px;
}}
QLabel#SummaryWarn {{
    color: #92400e;
    background: {WARN_BG};
    border-radius: 9px;
    padding: 8px 12px;
}}
QLabel#SummaryOk {{
    color: #166534;
    background: {OK_BG};
    border-radius: 9px;
    padding: 8px 12px;
}}
QLabel#Chip {{
    border-radius: 13px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
    background: {CARD2};
    color: {TEXT_SUB};
}}
QLabel#ChipOk {{
    border-radius: 13px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
    background: {OK_BG};
    color: {OK};
}}
QLabel#ChipWarn {{
    border-radius: 13px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
    background: {WARN_BG};
    color: {WARN};
}}
QLabel#Hint {{
    color: {TEXT_SUB};
    font-size: 12px;
}}
QLabel#ErrorTip {{
    color: {ERR};
    font-size: 12px;
}}
QLabel#DirPath {{
    color: {TEXT};
    background: {CARD2};
    border-radius: 8px;
    padding: 6px 10px;
}}

/* ---------- 按钮 ---------- */
QPushButton {{
    border-radius: 9px;
    padding: 7px 16px;
    background: {CARD};
    border: 1px solid {BORDER};
    color: {TEXT};
}}
QPushButton:hover {{
    background: {CARD2};
    border-color: #c9d2e3;
}}
QPushButton:pressed {{
    background: #e6ebf5;
}}
QPushButton:disabled {{
    color: {FAINT};
    background: {CARD2};
    border-color: {LINE};
}}
QPushButton#Primary {{
    background: {ACCENT};
    border: 1px solid {ACCENT};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: {ACCENT_DEEP};
    border-color: {ACCENT_DEEP};
}}
QPushButton#Primary:pressed {{
    background: #2758c4;
}}
QPushButton#Primary:disabled {{
    background: #a9c4fb;
    border-color: #a9c4fb;
    color: #f4f7ff;
}}
QPushButton#Small {{
    padding: 4px 12px;
    font-size: 12px;
    border-radius: 8px;
}}
QPushButton#Danger {{
    padding: 4px 12px;
    font-size: 12px;
    border-radius: 8px;
    color: {ERR};
}}
QPushButton#Danger:hover {{
    background: {ERR_BG};
    border-color: #f3c4c4;
}}

/* ---------- 输入框 ---------- */
QLineEdit {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 13px;
    selection-background-color: {ACCENT_DEEP};
}}
QLineEdit:focus {{
    border: 1px solid {ACCENT};
}}
QSpinBox {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 3px 6px;
    min-width: 46px;
}}

/* ---------- 域名表格 ---------- */
QTableWidget {{
    background: {CARD};
    border: 1px solid {LINE};
    border-radius: 10px;
    gridline-color: {LINE};
    outline: none;
    selection-background-color: {SEL_BG};
    selection-color: {TEXT};
}}
QTableWidget::item {{
    padding: 4px 8px;
    border: none;
}}
QHeaderView::section {{
    background: {CARD2};
    color: {TEXT_SUB};
    border: none;
    border-bottom: 1px solid {LINE};
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
}}

/* ---------- 下载任务卡片 ---------- */
QFrame#TaskCard {{
    background: {CARD};
    border: 1px solid {LINE};
    border-radius: 10px;
}}
QLabel#TaskName {{
    font-weight: 600;
    font-size: 13px;
}}
QLabel#TaskStatus {{
    color: {TEXT_SUB};
    font-size: 12px;
}}
QLabel#TaskError {{
    color: {ERR};
    font-size: 12px;
}}
QLabel#TaskDone {{
    color: {OK};
    font-size: 12px;
}}
QProgressBar {{
    background: #e9edf5;
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {ACCENT};
    border-radius: 4px;
}}
QProgressBar#Done::chunk {{
    background: {OK};
}}
QProgressBar#Err::chunk {{
    background: #f59b9b;
}}

QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #cfd6e4;
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    height: 0;
}}

/* ---------- 附件选择对话框 ---------- */
QListWidget {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 10px;
    outline: none;
    padding: 4px;
}}
QListWidget::item {{
    padding: 2px 4px;
    border-radius: 6px;
}}
QListWidget::item:hover {{
    background: {CARD2};
}}
QCheckBox {{
    spacing: 8px;
    background: transparent;
}}
"""
