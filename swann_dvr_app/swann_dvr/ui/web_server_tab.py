"""Embedded HTTP MJPEG web server control tab (from dvr_web_server.py)."""

from __future__ import annotations

import webbrowser
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..web_server import EmbeddedDvrWebServer


class WebServerTab(QWidget):
    """Start/stop the built-in browser live-grid server and monitor camera workers."""

    status_message = Signal(str, bool)
    _log_signal = Signal(str)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._server = EmbeddedDvrWebServer()
        self._log_signal.connect(self._append_log)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Top control bar
        top = QHBoxLayout()
        self.state_badge = QLabel("STOPPED", self)
        self.state_badge.setStyleSheet(
            "background: #3a2323; color: #f87171; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )
        top.addWidget(self.state_badge)

        self.url_label = QLabel("Not running", self)
        self.url_label.setStyleSheet("color: #9ba3b4;")
        top.addWidget(self.url_label)
        top.addStretch(1)

        self.start_btn = QPushButton("Start Web Server", self)
        self.start_btn.setProperty("role", "success")
        self.start_btn.clicked.connect(self.start_server)
        top.addWidget(self.start_btn)

        self.stop_btn = QPushButton("Stop Server", self)
        self.stop_btn.setProperty("role", "danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_server)
        top.addWidget(self.stop_btn)

        self.open_btn = QPushButton("Open in Browser", self)
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._open_browser)
        top.addWidget(self.open_btn)

        self.restart_all_btn = QPushButton("Restart All Streams", self)
        self.restart_all_btn.setEnabled(False)
        self.restart_all_btn.clicked.connect(self._restart_all)
        top.addWidget(self.restart_all_btn)

        root.addLayout(top)

        # Settings group
        cfg_group = QGroupBox("HTTP MJPEG Server Options", self)
        cfg_outer = QVBoxLayout(cfg_group)
        cfg_row = QHBoxLayout()

        left_form = QFormLayout()
        self.host_edit = QLineEdit(config.web_host, cfg_group)
        self.host_edit.setPlaceholderText("0.0.0.0 or 127.0.0.1")
        left_form.addRow("Bind Host:", self.host_edit)

        self.port_spin = QSpinBox(cfg_group)
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(config.web_port)
        left_form.addRow("HTTP Port:", self.port_spin)

        self.stream_box = QComboBox(cfg_group)
        self.stream_box.addItem("Sub (352x240, light)", "sub")
        self.stream_box.addItem("Main (704x480, HQ)", "main")
        idx = self.stream_box.findData(config.web_stream)
        if idx >= 0:
            self.stream_box.setCurrentIndex(idx)
        left_form.addRow("Stream:", self.stream_box)

        right_form = QFormLayout()
        self.fps_spin = QSpinBox(cfg_group)
        self.fps_spin.setRange(1, 30)
        self.fps_spin.setValue(config.web_fps)
        right_form.addRow("Output FPS:", self.fps_spin)

        self.quality_spin = QSpinBox(cfg_group)
        self.quality_spin.setRange(2, 31)
        self.quality_spin.setValue(config.web_quality)
        self.quality_spin.setToolTip("FFmpeg JPEG quality: 2 = best, 31 = smallest")
        right_form.addRow("JPEG Quality (2–31):", self.quality_spin)

        self.stall_spin = QDoubleSpinBox(cfg_group)
        self.stall_spin.setRange(3.0, 60.0)
        self.stall_spin.setSingleStep(1.0)
        self.stall_spin.setSuffix(" s")
        self.stall_spin.setValue(config.web_stall_timeout)
        right_form.addRow("Stall Timeout:", self.stall_spin)

        cfg_row.addLayout(left_form, 1)
        cfg_row.addSpacing(16)
        cfg_row.addLayout(right_form, 1)
        cfg_outer.addLayout(cfg_row)

        # FFmpeg path row underneath
        ff_row = QHBoxLayout()
        ff_row.addWidget(QLabel("FFmpeg Binary:", cfg_group))
        self.ffmpeg_edit = QLineEdit(config.resolved_ffmpeg(), cfg_group)
        self.ffmpeg_edit.setPlaceholderText("Auto-detected from PATH or project folder")
        ff_row.addWidget(self.ffmpeg_edit, 1)
        browse_btn = QPushButton("Browse...", cfg_group)
        browse_btn.clicked.connect(self._browse_ffmpeg)
        ff_row.addWidget(browse_btn)
        cfg_outer.addLayout(ff_row)

        root.addWidget(cfg_group)

        # Live camera workers status table
        status_group = QGroupBox("FFmpeg Camera Workers", self)
        status_layout = QVBoxLayout(status_group)
        self.table = QTableWidget(len(config.cameras), 7, status_group)
        self.table.setHorizontalHeaderLabels(
            ["Camera", "State", "FPS", "Frame Age", "Restarts", "Clients", "Last Error / Action"]
        )
        self.table.verticalHeader().setVisible(false_val := False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        for c in range(6):
            self.table.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.ResizeToContents
            )
        self.table.horizontalHeader().setSectionResizeMode(
            6, QHeaderView.ResizeMode.Stretch
        )
        self._init_table_rows()
        status_layout.addWidget(self.table)
        root.addWidget(status_group, 2)

        # Activity log
        log_group = QGroupBox("Server Log", self)
        log_layout = QVBoxLayout(log_group)
        self.log_box = QPlainTextEdit(log_group)
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(400)
        log_layout.addWidget(self.log_box)
        root.addWidget(log_group, 1)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self._refresh_status)

    def _init_table_rows(self) -> None:
        cams = self._config.cameras
        self.table.setRowCount(len(cams))
        for r, cam in enumerate(cams):
            self.table.setItem(r, 0, QTableWidgetItem(f"Camera {cam}"))
            self.table.setItem(r, 1, QTableWidgetItem("STOPPED"))
            self.table.setItem(r, 2, QTableWidgetItem("0.0"))
            self.table.setItem(r, 3, QTableWidgetItem("—"))
            self.table.setItem(r, 4, QTableWidgetItem("0"))
            self.table.setItem(r, 5, QTableWidgetItem("0"))
            self.table.setItem(r, 6, QTableWidgetItem(""))

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        if not self.ffmpeg_edit.text().strip():
            self.ffmpeg_edit.setText(config.resolved_ffmpeg())
        if not self._server.is_running:
            self._init_table_rows()

    def _browse_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select ffmpeg Executable", self.ffmpeg_edit.text() or ""
        )
        if path:
            self.ffmpeg_edit.setText(path)
            self._config.ffmpeg_path = path
            self._config.save()

    def start_server(self) -> None:
        host = self.host_edit.text().strip() or "0.0.0.0"
        port = self.port_spin.value()
        stream = str(self.stream_box.currentData())
        fps = self.fps_spin.value()
        quality = self.quality_spin.value()
        stall = self.stall_spin.value()
        ffmpeg_bin = self.ffmpeg_edit.text().strip() or self._config.resolved_ffmpeg()

        # Persist chosen web server preferences
        self._config.web_host = host
        self._config.web_port = port
        self._config.web_stream = stream
        self._config.web_fps = fps
        self._config.web_quality = quality
        self._config.web_stall_timeout = stall
        if ffmpeg_bin:
            self._config.ffmpeg_path = ffmpeg_bin
        self._config.save()

        try:
            self._server.start(
                self._config,
                host=host,
                port=port,
                stream=stream,
                fps=fps,
                quality=quality,
                stall_timeout=stall,
                ffmpeg_bin=ffmpeg_bin,
                on_log=lambda msg: self._log_signal.emit(msg),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Web Server Error", str(exc))
            self.status_message.emit(f"Failed to start web server: {exc}", True)
            return

        self._init_table_rows()
        self.state_badge.setText("RUNNING")
        self.state_badge.setStyleSheet(
            "background: #1b3b29; color: #4ade80; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )
        self.url_label.setText(f"Serving live grid at {self._server.url}")
        self._set_controls_running(True)
        self._poll_timer.start()
        self._refresh_status()
        self.status_message.emit(f"Web server started at {self._server.url}", False)

    def stop_server(self) -> None:
        self._poll_timer.stop()
        if self._server.is_running:
            self._server.stop()
            self._append_log("Web server stopped.")
        self.state_badge.setText("STOPPED")
        self.state_badge.setStyleSheet(
            "background: #3a2323; color: #f87171; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )
        self.url_label.setText("Not running")
        self._set_controls_running(False)
        self._init_table_rows()
        self.status_message.emit("Web server stopped", False)

    def _set_controls_running(self, running: bool) -> None:
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.open_btn.setEnabled(running)
        self.restart_all_btn.setEnabled(running)
        for widget in (
            self.host_edit,
            self.port_spin,
            self.stream_box,
            self.fps_spin,
            self.quality_spin,
            self.stall_spin,
            self.ffmpeg_edit,
        ):
            widget.setEnabled(not running)

    def _open_browser(self) -> None:
        if self._server.is_running:
            webbrowser.open(self._server.url)

    def _restart_all(self) -> None:
        if self._server.is_running:
            self._server.restart_all()
            self._append_log("Requested restart for all camera streams.")

    def _refresh_status(self) -> None:
        if not self._server.is_running:
            return
        statuses = self._server.statuses()
        self.table.setRowCount(len(statuses))
        for r, s in enumerate(statuses):
            self.table.setItem(r, 0, QTableWidgetItem(f"Camera {s['cam']}"))

            state_item = QTableWidgetItem(s["state"].upper())
            if s["state"] == "live":
                state_item.setForeground(QColor("#4ade80"))
            elif s["state"] in ("starting", "restarting"):
                state_item.setForeground(QColor("#fbbf24"))
            else:
                state_item.setForeground(QColor("#f87171"))
            self.table.setItem(r, 1, state_item)

            self.table.setItem(r, 2, QTableWidgetItem(f"{s['fps']:.1f}"))
            age = f"{s['frame_age_sec']:.1f}s" if s["frame_age_sec"] is not None else "—"
            self.table.setItem(r, 3, QTableWidgetItem(age))
            self.table.setItem(r, 4, QTableWidgetItem(str(s["restarts"])))
            self.table.setItem(r, 5, QTableWidgetItem(str(s["clients"])))
            self.table.setItem(r, 6, QTableWidgetItem(s["last_error"] or "OK"))

    def _append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.appendPlainText(f"[{ts}] {message}")
