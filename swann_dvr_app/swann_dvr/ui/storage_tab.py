"""Storage / Hard Disk status and format tab (from qt_alarms)."""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import DvrClient, FormatStatus, HddInfo, format_mb
from .workers import WorkerManager


class StorageTab(QWidget):
    """Display DVR HDD capacity/fullness and format disks with progress polling."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._loaded_once = False
        self._hdds: List[HddInfo] = []
        self._formatting_hdd_id: int = -1
        self._poll_in_flight = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("DVR Hard Disk Status:", self))
        top.addStretch(1)

        self.refresh_btn = QPushButton("Refresh", self)
        self.refresh_btn.clicked.connect(self.load_storage)
        top.addWidget(self.refresh_btn)

        self.format_btn = QPushButton("Format Selected Disk...", self)
        self.format_btn.setProperty("role", "danger")
        self.format_btn.clicked.connect(self.format_selected_disk)
        top.addWidget(self.format_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 8, self)
        self.table.setHorizontalHeaderLabels(
            ["ID", "Name", "Type", "Status", "Access", "Capacity", "Free", "Fullness"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for c in range(7):
            self.table.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.ResizeToContents
            )
        self.table.horizontalHeader().setSectionResizeMode(
            7, QHeaderView.ResizeMode.Stretch
        )
        root.addWidget(self.table, 1)

        note = QLabel(
            "Note: 100% full (0 MB free) is normal when loop recording is enabled — "
            "the DVR pre-allocates the drive and automatically overwrites the oldest footage.",
            self,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #8c93a3; font-size: 12px;")
        root.addWidget(note)

        prog_row = QHBoxLayout()
        self.format_label = QLabel("", self)
        self.format_progress = QProgressBar(self)
        self.format_progress.setRange(0, 100)
        self.format_progress.setValue(0)
        self.format_label.setVisible(False)
        self.format_progress.setVisible(False)
        prog_row.addWidget(self.format_label)
        prog_row.addWidget(self.format_progress, 1)
        root.addLayout(prog_row)

        self._format_timer = QTimer(self)
        self._format_timer.setInterval(1000)
        self._format_timer.timeout.connect(self._poll_format_status)

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        if self._loaded_once:
            self.load_storage()

    def on_tab_activated(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.load_storage()

    def load_storage(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.status_message.emit("Loading DVR storage status...", False)

        def _fetch():
            return DvrClient(self._config).get_hdds()

        def _done(hdds: List[HddInfo]):
            self._hdds = hdds
            self._populate_table(hdds)
            self.status_message.emit(f"Loaded {len(hdds)} hard disk(s)", False)

        def _err(msg: str):
            self.status_message.emit(f"Failed to load disk info: {msg}", True)

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.refresh_btn.setEnabled(True),
        )

    def _populate_table(self, hdds: List[HddInfo]) -> None:
        self.table.setRowCount(len(hdds))
        for r, h in enumerate(hdds):
            used_mb = max(0, h.capacity_mb - h.free_mb)
            pct = int(used_mb * 100 // h.capacity_mb) if h.capacity_mb > 0 else 0

            self.table.setItem(r, 0, QTableWidgetItem(str(h.id)))
            self.table.setItem(r, 1, QTableWidgetItem(h.name))
            self.table.setItem(r, 2, QTableWidgetItem(h.type))
            self.table.setItem(r, 3, QTableWidgetItem(h.status))
            self.table.setItem(r, 4, QTableWidgetItem(h.property))
            self.table.setItem(r, 5, QTableWidgetItem(format_mb(h.capacity_mb)))
            self.table.setItem(r, 6, QTableWidgetItem(format_mb(h.free_mb)))

            bar = QProgressBar(self.table)
            bar.setRange(0, 100)
            bar.setValue(pct)
            bar.setFormat(f"{pct}% used ({format_mb(used_mb)})")
            bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if pct >= 95:
                chunk_color = "#c0392b"
            elif pct >= 80:
                chunk_color = "#d68910"
            else:
                chunk_color = "#2d8a4e"
            bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {chunk_color}; }}")
            self.table.setCellWidget(r, 7, bar)

        if hdds and self.table.currentRow() < 0:
            self.table.selectRow(0)

    def format_selected_disk(self) -> None:
        if self._formatting_hdd_id > 0:
            return
        row = self.table.currentRow()
        if row < 0 or row >= len(self._hdds):
            QMessageBox.information(
                self, "Format Disk", "Select a disk from the table first."
            )
            return

        h = self._hdds[row]
        confirm, ok = QInputDialog.getText(
            self,
            "Confirm Format Disk",
            f"This will PERMANENTLY ERASE ALL RECORDINGS on:\n"
            f"  Disk {h.id} ({h.name}, {format_mb(h.capacity_mb)})\n\n"
            f"Type FORMAT in uppercase to confirm:",
            QLineEdit.EchoMode.Normal,
            "",
        )
        if not ok or confirm != "FORMAT":
            if ok:
                QMessageBox.information(
                    self,
                    "Cancelled",
                    "Format cancelled (confirmation text did not match 'FORMAT').",
                )
            return

        self._formatting_hdd_id = h.id
        self.format_btn.setEnabled(False)
        self.format_label.setText(f"Formatting disk {h.id}...")
        self.format_label.setVisible(True)
        self.format_progress.setValue(0)
        self.format_progress.setVisible(True)
        self.status_message.emit(f"Formatting disk {h.id} ({h.name})...", False)

        def _start_fmt():
            DvrClient(self._config).format_hdd(h.id)

        def _started(_):
            QTimer.singleShot(1500, self._begin_format_polling)

        def _err(msg: str):
            self._formatting_hdd_id = -1
            self.format_btn.setEnabled(True)
            self.format_label.setVisible(False)
            self.format_progress.setVisible(False)
            self.status_message.emit(f"Format failed: {msg}", True)
            QMessageBox.warning(self, "Format Error", f"Failed to format disk {h.id}:\n{msg}")

        self._workers.run(_start_fmt, on_success=_started, on_error=_err)

    def _begin_format_polling(self) -> None:
        if self._formatting_hdd_id > 0:
            self._poll_format_status()
            self._format_timer.start()

    def _poll_format_status(self) -> None:
        if self._formatting_hdd_id <= 0:
            self._format_timer.stop()
            return
        if self._poll_in_flight:
            return
        self._poll_in_flight = True
        hdd_id = self._formatting_hdd_id

        def _poll() -> Optional[FormatStatus]:
            return DvrClient(self._config).get_hdd_format_status(hdd_id)

        def _done(st: Optional[FormatStatus]):
            if self._formatting_hdd_id != hdd_id or st is None:
                return
            self.format_progress.setValue(st.percent)
            self.format_label.setText(f"Formatting disk {hdd_id}: {st.percent}%")
            if not st.formatting and st.percent >= 100:
                self._format_timer.stop()
                self._formatting_hdd_id = -1
                self.format_btn.setEnabled(True)
                self.format_label.setText(f"Disk {hdd_id} format complete.")
                self.status_message.emit(f"Disk {hdd_id} format complete.", False)
                self.load_storage()

        self._workers.run(
            _poll,
            on_success=_done,
            on_finished=lambda: setattr(self, "_poll_in_flight", False),
        )
