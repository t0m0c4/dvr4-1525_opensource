"""Cross-platform dark Fusion theme and shared styling constants."""

from __future__ import annotations

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #181a1f;
    color: #e6e8ec;
}
QWidget {
    color: #e6e8ec;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #2e323c;
    background-color: #1c1f26;
    border-radius: 4px;
}
QTabBar::tab {
    background-color: #232730;
    color: #aeb4c0;
    padding: 8px 16px;
    margin-right: 2px;
    border: 1px solid #2e323c;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    font-weight: 500;
}
QTabBar::tab:selected {
    background-color: #2d6cdf;
    color: #ffffff;
    border-color: #3d7cf0;
}
QTabBar::tab:hover:!selected {
    background-color: #2c313d;
    color: #ffffff;
}
QGroupBox {
    border: 1px solid #2f3440;
    border-radius: 6px;
    margin-top: 12px;
    padding-top: 10px;
    font-weight: 600;
    color: #d6dbe6;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}
QPushButton {
    background-color: #2b303b;
    color: #e6e8ec;
    border: 1px solid #3f4656;
    border-radius: 4px;
    padding: 5px 12px;
}
QPushButton:hover {
    background-color: #363c4a;
    border-color: #535c70;
}
QPushButton:pressed {
    background-color: #232730;
}
QPushButton:checked {
    background-color: #2d6cdf;
    border-color: #4f88f0;
    color: #ffffff;
}
QPushButton:disabled {
    background-color: #22252d;
    color: #6c7382;
    border-color: #2d313b;
}
QPushButton[role="primary"] {
    background-color: #2d6cdf;
    border-color: #4f88f0;
    color: #ffffff;
    font-weight: 600;
    padding: 6px 14px;
}
QPushButton[role="primary"]:hover {
    background-color: #3878eb;
}
QPushButton[role="danger"] {
    background-color: #b83227;
    border-color: #d44337;
    color: #ffffff;
    font-weight: 600;
    padding: 6px 14px;
}
QPushButton[role="danger"]:hover {
    background-color: #cf3b2f;
}
QPushButton[role="success"] {
    background-color: #237a46;
    border-color: #2f9959;
    color: #ffffff;
    font-weight: 600;
    padding: 6px 14px;
}
QPushButton[role="success"]:hover {
    background-color: #2b8f53;
}
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit, QDateTimeEdit, QPlainTextEdit {
    background-color: #14161b;
    color: #e6e8ec;
    border: 1px solid #383e4c;
    border-radius: 4px;
    padding: 4px 8px;
}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QDateEdit:focus, QTimeEdit:focus, QDateTimeEdit:focus, QPlainTextEdit:focus {
    border-color: #4f88f0;
}
QComboBox QAbstractItemView {
    background-color: #1c1f26;
    color: #e6e8ec;
    selection-background-color: #2d6cdf;
    border: 1px solid #383e4c;
}
QTableWidget {
    background-color: #14161b;
    alternate-background-color: #1a1d24;
    gridline-color: #2a2f3a;
    border: 1px solid #2f3440;
    border-radius: 4px;
    selection-background-color: #254b8a;
    selection-color: #ffffff;
}
QHeaderView::section {
    background-color: #232730;
    color: #cfd5e0;
    padding: 6px 8px;
    border: none;
    border-right: 1px solid #2f3440;
    border-bottom: 1px solid #2f3440;
    font-weight: 600;
}
QProgressBar {
    background-color: #14161b;
    border: 1px solid #383e4c;
    border-radius: 4px;
    text-align: center;
    color: #ffffff;
    min-height: 18px;
}
QProgressBar::chunk {
    background-color: #2d6cdf;
    border-radius: 3px;
}
QStatusBar {
    background-color: #14161b;
    border-top: 1px solid #2a2f3a;
    color: #b8bfcc;
}
QScrollArea {
    border: none;
    background: transparent;
}
"""
