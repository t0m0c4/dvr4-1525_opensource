"""DVR Time, Timezone, and NTP configuration tab (from dvr_set_time.py)."""

from __future__ import annotations

from datetime import datetime
from typing import List

from PySide6.QtCore import QDateTime, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import (
    DvrClient,
    DvrTimeInfo,
    NtpServerInfo,
    build_posix_tz,
    build_time_xml,
)
from .workers import WorkerManager


class TimeTab(QWidget):
    """Inspect and synchronize Swann DVR clock, POSIX timezone, and NTP mode."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._loaded_once = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Current DVR status
        cur_group = QGroupBox("Current DVR Clock & NTP Status", self)
        cur_layout = QVBoxLayout(cur_group)
        cur_form = QFormLayout()

        self.dvr_mode_lbl = QLabel("—", cur_group)
        self.dvr_time_lbl = QLabel("—", cur_group)
        self.dvr_tz_lbl = QLabel("—", cur_group)
        self.ntp_lbl = QLabel("—", cur_group)
        self.pc_time_lbl = QLabel("", cur_group)

        cur_form.addRow("DVR Time Mode:", self.dvr_mode_lbl)
        cur_form.addRow("DVR Local Time:", self.dvr_time_lbl)
        cur_form.addRow("DVR Timezone:", self.dvr_tz_lbl)
        cur_form.addRow("Configured NTP:", self.ntp_lbl)
        cur_form.addRow("This PC Local Time:", self.pc_time_lbl)
        cur_layout.addLayout(cur_form)

        cur_btns = QHBoxLayout()
        self.refresh_btn = QPushButton("Read DVR Time", cur_group)
        self.refresh_btn.clicked.connect(self.load_time_info)
        cur_btns.addWidget(self.refresh_btn)
        cur_btns.addStretch(1)
        cur_layout.addLayout(cur_btns)
        root.addWidget(cur_group)

        # Update configuration
        edit_group = QGroupBox("Update DVR Time & Timezone", self)
        edit_layout = QVBoxLayout(edit_group)
        edit_form = QFormLayout()

        self.mode_box = QComboBox(edit_group)
        self.mode_box.addItem("NTP (keep NTP sync, update timezone)", "NTP")
        self.mode_box.addItem("Manual (set clock explicitly)", "manual")
        self.mode_box.currentIndexChanged.connect(self._on_inputs_changed)
        edit_form.addRow("Time Mode:", self.mode_box)

        self.dst_cb = QCheckBox(
            "Append US DST rule (2nd Sun Mar → 1st Sun Nov)", edit_group
        )
        self.dst_cb.toggled.connect(self._on_auto_tz_changed)
        edit_form.addRow("Daylight Saving:", self.dst_cb)

        tz_row = QHBoxLayout()
        self.custom_tz_cb = QCheckBox("Custom PSIA TZ:", edit_group)
        self.custom_tz_cb.toggled.connect(self._on_inputs_changed)
        self.tz_edit = QLineEdit(edit_group)
        self.tz_edit.setPlaceholderText("e.g. CST+5:00:00")
        self.tz_edit.textChanged.connect(self._update_preview)
        tz_row.addWidget(self.custom_tz_cb)
        tz_row.addWidget(self.tz_edit, 1)
        edit_form.addRow("Timezone String:", tz_row)

        dt_row = QHBoxLayout()
        self.dt_edit = QDateTimeEdit(QDateTime.currentDateTime(), edit_group)
        self.dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_edit.setCalendarPopup(True)
        self.dt_edit.dateTimeChanged.connect(self._update_preview)
        self.use_now_btn = QPushButton("Use PC Now", edit_group)
        self.use_now_btn.clicked.connect(self._set_pc_now)
        dt_row.addWidget(self.dt_edit)
        dt_row.addWidget(self.use_now_btn)
        dt_row.addStretch(1)
        edit_form.addRow("Manual Date/Time:", dt_row)

        edit_layout.addLayout(edit_form)

        # XML Preview
        edit_layout.addWidget(QLabel("XML Payload Preview (PUT /PSIA/System/time):", edit_group))
        self.preview_box = QPlainTextEdit(edit_group)
        self.preview_box.setReadOnly(True)
        self.preview_box.setMaximumHeight(150)
        edit_layout.addWidget(self.preview_box)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.apply_btn = QPushButton("Apply Time Settings to DVR", edit_group)
        self.apply_btn.setProperty("role", "primary")
        self.apply_btn.clicked.connect(self.apply_time_settings)
        btn_row.addWidget(self.apply_btn)
        edit_layout.addLayout(btn_row)

        root.addWidget(edit_group, 1)

        # Live PC clock ticker
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._tick_pc_clock)
        self._clock_timer.start()
        self._tick_pc_clock()
        self._on_auto_tz_changed()
        self._on_inputs_changed()

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        if self._loaded_once:
            self.load_time_info()

    def on_tab_activated(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.load_time_info()

    def _tick_pc_clock(self) -> None:
        now = datetime.now().astimezone()
        self.pc_time_lbl.setText(now.isoformat(timespec="seconds"))

    def _set_pc_now(self) -> None:
        self.dt_edit.setDateTime(QDateTime.currentDateTime())
        self._update_preview()

    def _on_auto_tz_changed(self) -> None:
        if not self.custom_tz_cb.isChecked():
            tz = build_posix_tz(datetime.now().astimezone(), enable_dst=self.dst_cb.isChecked())
            self.tz_edit.setText(tz)
        self._update_preview()

    def _on_inputs_changed(self) -> None:
        is_manual = self.mode_box.currentData() == "manual"
        self.dt_edit.setEnabled(is_manual)
        self.use_now_btn.setEnabled(is_manual)

        custom_tz = self.custom_tz_cb.isChecked()
        self.tz_edit.setReadOnly(not custom_tz)
        self.dst_cb.setEnabled(not custom_tz)
        if not custom_tz:
            self._on_auto_tz_changed()
        else:
            self._update_preview()

    def _current_payload(self) -> str:
        mode = str(self.mode_box.currentData())
        tz_str = self.tz_edit.text().strip() or build_posix_tz(
            datetime.now().astimezone(), enable_dst=self.dst_cb.isChecked()
        )
        local_dt = None
        if mode == "manual":
            local_dt = self.dt_edit.dateTime().toPython()
        return build_time_xml(mode, tz_str, local_dt=local_dt)

    def _update_preview(self) -> None:
        self.preview_box.setPlainText(self._current_payload())

    def load_time_info(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.status_message.emit("Reading DVR time & NTP settings...", False)

        def _fetch():
            client = DvrClient(self._config)
            info = client.get_time()
            ntp: List[NtpServerInfo] = []
            try:
                ntp = client.get_ntp_servers()
            except Exception:
                pass
            return info, ntp

        def _done(result):
            info, ntp = result
            self._populate_status(info, ntp)
            self.status_message.emit("Loaded DVR clock & NTP settings", False)

        def _err(msg: str):
            self.status_message.emit(f"Failed to read DVR time: {msg}", True)

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.refresh_btn.setEnabled(True),
        )

    def _populate_status(self, info: DvrTimeInfo, ntp: List[NtpServerInfo]) -> None:
        self.dvr_mode_lbl.setText(info.time_mode or "—")
        self.dvr_time_lbl.setText(info.local_time or "—")
        self.dvr_tz_lbl.setText(info.time_zone or "—")
        if ntp:
            lines = [
                f"{s.host}:{s.port} (interval: {s.interval} min)" for s in ntp
            ]
            self.ntp_lbl.setText("; ".join(lines))
        else:
            self.ntp_lbl.setText("None reported")

    def apply_time_settings(self) -> None:
        payload = self._current_payload()
        reply = QMessageBox.question(
            self,
            "Apply DVR Time Settings",
            f"Send the following time settings to {self._config.dvr_ip}?\n\n{payload}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.apply_btn.setEnabled(False)
        self.status_message.emit("Updating DVR time settings...", False)

        def _apply():
            client = DvrClient(self._config)
            code, status_str = client.set_time(payload)
            updated = client.get_time()
            ntp = []
            try:
                ntp = client.get_ntp_servers()
            except Exception:
                pass
            return code, status_str, updated, ntp

        def _done(result):
            code, status_str, updated, ntp = result
            self._populate_status(updated, ntp)
            self.status_message.emit(
                f"Updated DVR time (statusCode={code}, statusString={status_str})", False
            )

        def _err(msg: str):
            self.status_message.emit(f"Failed to update DVR time: {msg}", True)
            QMessageBox.warning(self, "Time Sync Error", f"Failed to update DVR time:\n{msg}")

        self._workers.run(
            _apply,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.apply_btn.setEnabled(True),
        )
