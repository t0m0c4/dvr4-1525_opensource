"""DVR connection settings dialog with live Test Connection & Device Info."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ..config import DvrConfig
from ..dvr_client import DeviceInfo, DvrClient
from .workers import WorkerManager


class ConnectionSettingsDialog(QDialog):
    """Modal dialog to configure DVR IP, ports, credentials, and paths."""

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("DVR Connection & Settings")
        self.setMinimumWidth(480)
        self._orig = config
        self._workers = WorkerManager(self)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        conn_group = QGroupBox("Swann DVR4-1525 Connection", self)
        form = QFormLayout(conn_group)

        self.ip_edit = QLineEdit(config.dvr_ip, conn_group)
        form.addRow("DVR IP / Host:", self.ip_edit)

        self.http_port_spin = QSpinBox(conn_group)
        self.http_port_spin.setRange(1, 65535)
        self.http_port_spin.setValue(config.http_port)
        form.addRow("HTTP (PSIA) Port:", self.http_port_spin)

        self.rtsp_port_spin = QSpinBox(conn_group)
        self.rtsp_port_spin.setRange(1, 65535)
        self.rtsp_port_spin.setValue(config.rtsp_port)
        form.addRow("RTSP Port:", self.rtsp_port_spin)

        self.user_edit = QLineEdit(config.username, conn_group)
        form.addRow("Username:", self.user_edit)

        self.pass_edit = QLineEdit(config.password, conn_group)
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password:", self.pass_edit)

        self.snap_ms_spin = QSpinBox(conn_group)
        self.snap_ms_spin.setRange(100, 5000)
        self.snap_ms_spin.setSingleStep(50)
        self.snap_ms_spin.setSuffix(" ms")
        self.snap_ms_spin.setValue(config.snapshot_interval_ms)
        form.addRow("Snapshot Poll Interval:", self.snap_ms_spin)

        root.addWidget(conn_group)

        paths_group = QGroupBox("Local Paths", self)
        pform = QFormLayout(paths_group)

        ff_row = QHBoxLayout()
        self.ffmpeg_edit = QLineEdit(config.ffmpeg_path or config.resolved_ffmpeg(), paths_group)
        self.ffmpeg_edit.setPlaceholderText("Auto-detected from PATH or repo folder")
        ff_btn = QPushButton("Browse...", paths_group)
        ff_btn.clicked.connect(self._browse_ffmpeg)
        ff_row.addWidget(self.ffmpeg_edit, 1)
        ff_row.addWidget(ff_btn)
        pform.addRow("FFmpeg Binary:", ff_row)

        exp_row = QHBoxLayout()
        self.export_edit = QLineEdit(config.export_dir, paths_group)
        exp_btn = QPushButton("Browse...", paths_group)
        exp_btn.clicked.connect(self._browse_export)
        exp_row.addWidget(self.export_edit, 1)
        exp_row.addWidget(exp_btn)
        pform.addRow("Default Export Dir:", exp_row)

        root.addWidget(paths_group)

        # Test connection area
        test_row = QHBoxLayout()
        self.test_btn = QPushButton("Test Connection", self)
        self.test_btn.clicked.connect(self._test_connection)
        test_row.addWidget(self.test_btn)

        self.test_result = QLabel("Click 'Test Connection' to verify PSIA access.", self)
        self.test_result.setWordWrap(True)
        self.test_result.setStyleSheet("color: #9ba3b4; font-size: 12px;")
        test_row.addWidget(self.test_result, 1)
        root.addLayout(test_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _browse_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select ffmpeg Executable", self.ffmpeg_edit.text() or ""
        )
        if path:
            self.ffmpeg_edit.setText(path)

    def _browse_export(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Export Directory", self.export_edit.text() or ""
        )
        if folder:
            self.export_edit.setText(folder)

    def build_config(self) -> DvrConfig:
        return DvrConfig(
            dvr_ip=self.ip_edit.text().strip() or self._orig.dvr_ip,
            http_port=self.http_port_spin.value(),
            rtsp_port=self.rtsp_port_spin.value(),
            username=self.user_edit.text().strip() or self._orig.username,
            password=self.pass_edit.text(),
            cameras=list(self._orig.cameras),
            export_dir=self.export_edit.text().strip() or self._orig.export_dir,
            ffmpeg_path=self.ffmpeg_edit.text().strip(),
            snapshot_interval_ms=self.snap_ms_spin.value(),
            web_host=self._orig.web_host,
            web_port=self._orig.web_port,
            web_stream=self._orig.web_stream,
            web_fps=self._orig.web_fps,
            web_quality=self._orig.web_quality,
            web_stall_timeout=self._orig.web_stall_timeout,
        )

    def _test_connection(self) -> None:
        cfg = self.build_config()
        self.test_btn.setEnabled(False)
        self.test_result.setStyleSheet("color: #fbbf24; font-size: 12px;")
        self.test_result.setText(f"Connecting to {cfg.base_url}...")

        def _probe() -> DeviceInfo:
            return DvrClient(cfg).get_device_info()

        def _done(info: DeviceInfo):
            parts = [p for p in (info.model, info.firmware_version, info.serial_number) if p]
            summary = " | ".join(parts) if parts else "Connected"
            self.test_result.setStyleSheet("color: #4ade80; font-size: 12px;")
            self.test_result.setText(f"OK — {summary}")

        def _err(msg: str):
            self.test_result.setStyleSheet("color: #f87171; font-size: 12px;")
            self.test_result.setText(f"Failed: {msg}")

        self._workers.run(
            _probe,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.test_btn.setEnabled(True),
        )
