"""Unified MainWindow combining all Swann DVR viewing, config, export, and server tools."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import DeviceInfo, DvrClient
from .alarms_tab import SystemAlarmsTab
from .export_tab import ExportTab
from .live_view_tab import LiveViewTab
from .motion_tab import MotionTab
from .settings_dialog import ConnectionSettingsDialog
from .storage_tab import StorageTab
from .time_tab import TimeTab
from .web_server_tab import WebServerTab
from .workers import WorkerManager


class MainWindow(QMainWindow):
    """Top-level Swann DVR Studio window."""

    def __init__(self, config: DvrConfig, auto_start_live: bool = True, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._last_tab_index = 0

        self.resize(1220, 780)
        self._update_window_title()

        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 6)
        root.setSpacing(6)

        # Global header bar
        header = QHBoxLayout()
        header.setSpacing(10)

        title = QLabel("Swann DVR Studio", central)
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #ffffff;")
        header.addWidget(title)

        self.conn_badge = QLabel("", central)
        self.conn_badge.setStyleSheet(
            "background: #232833; color: #9ec0ff; padding: 3px 10px; "
            "border-radius: 4px; font-size: 12px;"
        )
        self._update_conn_badge()
        header.addWidget(self.conn_badge)

        header.addStretch(1)

        self.info_btn = QPushButton("Device Info", central)
        self.info_btn.clicked.connect(self._show_device_info)
        header.addWidget(self.info_btn)

        settings_btn = QPushButton("Connection Settings...", central)
        settings_btn.clicked.connect(self._open_settings)
        header.addWidget(settings_btn)

        root.addLayout(header)

        # Tabs
        self.tabs = QTabWidget(central)
        self.live_tab = LiveViewTab(self._config, self.tabs)
        self.motion_tab = MotionTab(self._config, self.tabs)
        self.alarms_tab = SystemAlarmsTab(self._config, self.tabs)
        self.storage_tab = StorageTab(self._config, self.tabs)
        self.export_tab = ExportTab(self._config, self.tabs)
        self.time_tab = TimeTab(self._config, self.tabs)
        self.web_tab = WebServerTab(self._config, self.tabs)

        self.tabs.addTab(self.live_tab, "Live View")
        self.tabs.addTab(self.motion_tab, "Motion & Schedules")
        self.tabs.addTab(self.alarms_tab, "System Alarms")
        self.tabs.addTab(self.storage_tab, "Storage / Disk")
        self.tabs.addTab(self.export_tab, "Recordings / Export")
        self.tabs.addTab(self.time_tab, "Time & NTP")
        self.tabs.addTab(self.web_tab, "Web Server")

        for tab in (
            self.live_tab,
            self.motion_tab,
            self.alarms_tab,
            self.storage_tab,
            self.export_tab,
            self.time_tab,
            self.web_tab,
        ):
            tab.status_message.connect(self.set_status)

        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        # Status bar
        self.status_label = QLabel("Ready", self)
        self.statusBar().addWidget(self.status_label, 1)

        if auto_start_live:
            QTimer.singleShot(150, self.live_tab.start_initial)

    def _update_window_title(self) -> None:
        self.setWindowTitle(f"Swann DVR Studio — {self._config.dvr_ip}")

    def _update_conn_badge(self) -> None:
        self.conn_badge.setText(
            f"DVR: {self._config.dvr_ip}  |  HTTP :{self._config.http_port}  |  RTSP :{self._config.rtsp_port}"
        )

    def set_status(self, text: str, is_error: bool = False) -> None:
        self.status_label.setText(text)
        if is_error:
            self.status_label.setStyleSheet("color: #f87171; font-weight: 600;")
        else:
            self.status_label.setStyleSheet("color: #b8bfcc;")

    def _on_tab_changed(self, new_index: int) -> None:
        prev_widget = self.tabs.widget(self._last_tab_index)
        if prev_widget is self.live_tab and new_index != self._last_tab_index:
            self.live_tab.on_tab_deactivated()

        self._last_tab_index = new_index
        cur = self.tabs.widget(new_index)
        if hasattr(cur, "on_tab_activated"):
            cur.on_tab_activated()  # type: ignore[attr-defined]

    def _open_settings(self) -> None:
        dlg = ConnectionSettingsDialog(self._config, self)
        if dlg.exec():
            self._config = dlg.build_config()
            self._config.save()
            self._update_window_title()
            self._update_conn_badge()

            is_live_active = self.tabs.currentWidget() is self.live_tab
            self.live_tab.update_config(self._config, restart=is_live_active)
            self.motion_tab.update_config(self._config)
            self.alarms_tab.update_config(self._config)
            self.storage_tab.update_config(self._config)
            self.export_tab.update_config(self._config)
            self.time_tab.update_config(self._config)
            self.web_tab.update_config(self._config)
            self.set_status(f"Saved connection settings ({self._config.dvr_ip})", False)

    def _show_device_info(self) -> None:
        self.info_btn.setEnabled(False)
        self.set_status(f"Querying device info from {self._config.dvr_ip}...", False)

        def _fetch() -> DeviceInfo:
            return DvrClient(self._config).get_device_info()

        def _done(info: DeviceInfo):
            details = (
                f"Device Name: {info.device_name or '—'}\n"
                f"Model: {info.model or '—'}\n"
                f"Serial Number: {info.serial_number or '—'}\n"
                f"MAC Address: {info.mac_address or '—'}\n"
                f"Firmware: {info.firmware_version or '—'}\n"
                f"Firmware Date: {info.firmware_released_date or '—'}"
            )
            self.set_status(f"Connected to {info.model or self._config.dvr_ip}", False)
            QMessageBox.information(self, "DVR Device Info", details)

        def _err(msg: str):
            self.set_status(f"Device info error: {msg}", True)
            QMessageBox.warning(
                self, "Connection Failed", f"Could not query {self._config.base_url}:\n{msg}"
            )

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.info_btn.setEnabled(True),
        )

    def closeEvent(self, event) -> None:
        self.live_tab.stop_all_streams()
        self.web_tab.stop_server()
        self.export_tab.stop_active_downloads()
        self._workers.wait_all(1000)
        super().closeEvent(event)
