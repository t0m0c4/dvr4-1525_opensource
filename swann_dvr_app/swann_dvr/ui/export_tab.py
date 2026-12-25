"""Recordings search, download, and optional MP4 remux tab (from dvr_export.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime
from typing import List

from PySide6.QtCore import QDate, Qt, QThread, QTime, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import (
    DvrClient,
    RecordingClip,
    clip_duration_str,
    format_dvr_timestamp,
    local_window_to_dvr_iso,
)
from .workers import WorkerManager

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class DownloadBatchWorker(QThread):
    """Downloads a list of RecordingClip items sequentially with progress & optional MP4 remux."""

    file_started = Signal(int, int, str)  # idx (1-based), total, filename
    file_progress = Signal(int, int)      # bytes written, expected bytes (or -1)
    file_finished = Signal(str)           # summary message
    batch_finished = Signal(int, int)     # saved_count, total
    failed = Signal(str)

    def __init__(
        self,
        config: DvrConfig,
        clips: List[RecordingClip],
        output_dir: str,
        remux_mp4: bool = False,
        ffmpeg_bin: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._config = config
        self._clips = clips
        self._output_dir = output_dir
        self._remux_mp4 = remux_mp4
        self._ffmpeg_bin = ffmpeg_bin
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        client = DvrClient(self._config)
        total = len(self._clips)
        saved = 0
        try:
            for idx, clip in enumerate(self._clips, start=1):
                if self._cancel.is_set():
                    break
                filename = clip.default_filename
                filepath = os.path.join(self._output_dir, filename)
                self.file_started.emit(idx, total, filename)

                def _cb(written: int, expected):
                    self.file_progress.emit(written, expected if expected is not None else -1)

                written, expected = client.download_recording(
                    clip.uri,
                    filepath,
                    progress_cb=_cb,
                    cancel_check=self._cancel.is_set,
                )
                mb = written / (1024 * 1024)
                msg = f"Saved {filename} ({mb:.2f} MB)"
                if expected is not None and written != expected:
                    msg += f" [warning: expected {expected} B]"

                if self._remux_mp4 and self._ffmpeg_bin and not self._cancel.is_set():
                    mp4_path = os.path.splitext(filepath)[0] + ".mp4"
                    kwargs = {}
                    if _CREATE_NO_WINDOW:
                        kwargs["creationflags"] = _CREATE_NO_WINDOW
                    proc = subprocess.run(
                        [
                            self._ffmpeg_bin,
                            "-y",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-i",
                            filepath,
                            "-c",
                            "copy",
                            mp4_path,
                        ],
                        capture_output=True,
                        text=True,
                        **kwargs,
                    )
                    if proc.returncode == 0:
                        msg += f" → remuxed to {os.path.basename(mp4_path)}"
                    else:
                        err_tail = (proc.stderr or "").strip().splitlines()
                        msg += f" (MP4 remux failed: {err_tail[-1] if err_tail else proc.returncode})"

                saved += 1
                self.file_finished.emit(msg)
        except InterruptedError:
            self.failed.emit("Download cancelled.")
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.batch_finished.emit(saved, total)


class ExportTab(QWidget):
    """Search DVR recordings by channel/date/time and download clips to disk."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._clips: List[RecordingClip] = []
        self._dl_worker: DownloadBatchWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Search filters
        search_group = QGroupBox("Search Recordings", self)
        s_row = QHBoxLayout(search_group)
        s_row.setSpacing(8)

        s_row.addWidget(QLabel("Channel:", search_group))
        self.channel_box = QComboBox(search_group)
        self._populate_channels()
        s_row.addWidget(self.channel_box)

        s_row.addWidget(QLabel("Date (Local):", search_group))
        self.date_edit = QDateEdit(QDate.currentDate(), search_group)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.setCalendarPopup(True)
        s_row.addWidget(self.date_edit)

        s_row.addWidget(QLabel("Start:", search_group))
        self.start_time = QTimeEdit(QTime(0, 0, 0), search_group)
        self.start_time.setDisplayFormat("HH:mm:ss")
        s_row.addWidget(self.start_time)

        s_row.addWidget(QLabel("End:", search_group))
        self.end_time = QTimeEdit(QTime(23, 59, 59), search_group)
        self.end_time.setDisplayFormat("HH:mm:ss")
        s_row.addWidget(self.end_time)

        s_row.addStretch(1)

        self.search_btn = QPushButton("Search DVR", search_group)
        self.search_btn.setProperty("role", "primary")
        self.search_btn.clicked.connect(self.search_recordings)
        s_row.addWidget(self.search_btn)

        root.addWidget(search_group)

        # Selection actions row
        sel_row = QHBoxLayout()
        self.count_label = QLabel("No search run yet.", self)
        sel_row.addWidget(self.count_label)
        sel_row.addStretch(1)

        sel_all_btn = QPushButton("Select All", self)
        sel_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        sel_none_btn = QPushButton("Select None", self)
        sel_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        sel_row.addWidget(sel_all_btn)
        sel_row.addWidget(sel_none_btn)
        root.addLayout(sel_row)

        # Results table
        self.table = QTableWidget(0, 6, self)
        self.table.setHorizontalHeaderLabels(
            ["Export", "Channel", "Start (DVR Local)", "End (DVR Local)", "Duration", "Size"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.ResizeToContents
        )
        root.addWidget(self.table, 1)

        # Export options & download bar
        out_group = QGroupBox("Download & Export", self)
        out_layout = QVBoxLayout(out_group)

        dir_row = QHBoxLayout()
        dir_row.addWidget(QLabel("Output Folder:", out_group))
        self.dir_edit = QLineEdit(self._config.export_dir, out_group)
        dir_row.addWidget(self.dir_edit, 1)

        browse_btn = QPushButton("Browse...", out_group)
        browse_btn.clicked.connect(self._browse_dir)
        dir_row.addWidget(browse_btn)

        open_btn = QPushButton("Open Folder", out_group)
        open_btn.clicked.connect(self._open_export_dir)
        dir_row.addWidget(open_btn)
        out_layout.addLayout(dir_row)

        dl_row = QHBoxLayout()
        self.remux_cb = QCheckBox("Also remux downloaded .mpg to .mp4 (ffmpeg -c copy)", out_group)
        self.remux_cb.setChecked(False)
        dl_row.addWidget(self.remux_cb)
        dl_row.addStretch(1)

        self.download_btn = QPushButton("Download Selected", out_group)
        self.download_btn.setProperty("role", "success")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self.download_selected)
        dl_row.addWidget(self.download_btn)

        self.cancel_btn = QPushButton("Cancel", out_group)
        self.cancel_btn.setProperty("role", "danger")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_download)
        dl_row.addWidget(self.cancel_btn)
        out_layout.addLayout(dl_row)

        prog_row = QHBoxLayout()
        self.dl_label = QLabel("Idle", out_group)
        self.dl_progress = QProgressBar(out_group)
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(0)
        prog_row.addWidget(self.dl_label, 1)
        prog_row.addWidget(self.dl_progress, 2)
        out_layout.addLayout(prog_row)

        root.addWidget(out_group)

    def _populate_channels(self) -> None:
        self.channel_box.clear()
        self.channel_box.addItem("All Cameras (1–4)", "all")
        for cam in self._config.cameras:
            track = cam * 100 + 1
            self.channel_box.addItem(f"Camera {cam} (track {track})", track)

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        self._populate_channels()
        if not self.dir_edit.text().strip():
            self.dir_edit.setText(config.export_dir)

    def _browse_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Export Directory", self.dir_edit.text() or ""
        )
        if folder:
            self.dir_edit.setText(folder)
            self._config.export_dir = folder
            self._config.save()

    def _open_export_dir(self) -> None:
        folder = self.dir_edit.text().strip() or self._config.export_dir
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(folder)))

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item is not None:
                item.setCheckState(state)

    def search_recordings(self) -> None:
        qdate = self.date_edit.date()
        qt_start = self.start_time.time()
        qt_end = self.end_time.time()

        local_start = datetime(
            qdate.year(),
            qdate.month(),
            qdate.day(),
            qt_start.hour(),
            qt_start.minute(),
            qt_start.second(),
        )
        local_end = datetime(
            qdate.year(),
            qdate.month(),
            qdate.day(),
            qt_end.hour(),
            qt_end.minute(),
            qt_end.second(),
        )

        if local_start >= local_end:
            QMessageBox.warning(
                self, "Invalid Time Range", "Start time must be earlier than end time."
            )
            return

        start_iso, end_iso = local_window_to_dvr_iso(local_start, local_end)
        chan_data = self.channel_box.currentData()
        if chan_data == "all":
            tracks = [c * 100 + 1 for c in self._config.cameras]
        else:
            tracks = [int(chan_data)]

        self.search_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.count_label.setText("Searching DVR...")
        self.status_message.emit(
            f"Searching recordings ({local_start:%Y-%m-%d %H:%M:%S} to {local_end:%H:%M:%S})...",
            False,
        )

        def _search() -> List[RecordingClip]:
            client = DvrClient(self._config)
            found: List[RecordingClip] = []
            for track in tracks:
                found.extend(client.search_recordings(start_iso, end_iso, track))
            found.sort(key=lambda c: (c.start or "", c.channel))
            return found

        def _done(clips: List[RecordingClip]):
            self._clips = clips
            self._populate_table(clips)
            self.download_btn.setEnabled(bool(clips) and self._dl_worker is None)
            self.count_label.setText(f"Found {len(clips)} recording clip(s).")
            self.status_message.emit(f"Found {len(clips)} recording(s)", False)

        def _err(msg: str):
            self.count_label.setText("Search failed.")
            self.status_message.emit(f"Recording search failed: {msg}", True)
            QMessageBox.warning(self, "Search Error", f"Failed to search recordings:\n{msg}")

        self._workers.run(
            _search,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.search_btn.setEnabled(True),
        )

    def _populate_table(self, clips: List[RecordingClip]) -> None:
        self.table.setRowCount(len(clips))
        for r, c in enumerate(clips):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(r, 0, chk)

            self.table.setItem(r, 1, QTableWidgetItem(f"Cam {c.camera} ({c.channel})"))
            self.table.setItem(r, 2, QTableWidgetItem(format_dvr_timestamp(c.start)))
            self.table.setItem(r, 3, QTableWidgetItem(format_dvr_timestamp(c.end)))
            self.table.setItem(r, 4, QTableWidgetItem(clip_duration_str(c.start, c.end)))
            size_str = (
                f"{c.size_bytes / (1024 * 1024):.1f} MB"
                if c.size_bytes is not None
                else "—"
            )
            self.table.setItem(r, 5, QTableWidgetItem(size_str))

    def download_selected(self) -> None:
        if self._dl_worker is not None:
            return
        selected: List[RecordingClip] = []
        for r, clip in enumerate(self._clips):
            item = self.table.item(r, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selected.append(clip)

        if not selected:
            QMessageBox.information(
                self, "No Clips Selected", "Check at least one recording to download."
            )
            return

        out_dir = self.dir_edit.text().strip() or self._config.export_dir
        self._config.export_dir = out_dir
        self._config.save()

        remux = self.remux_cb.isChecked()
        ffmpeg_bin = self._config.resolved_ffmpeg() if remux else ""
        if remux and not ffmpeg_bin:
            QMessageBox.warning(
                self,
                "FFmpeg Not Found",
                "MP4 remux was checked, but ffmpeg was not found. "
                "Clips will be downloaded as .mpg only.",
            )
            remux = False

        self.download_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.dl_progress.setValue(0)

        worker = DownloadBatchWorker(
            self._config,
            selected,
            out_dir,
            remux_mp4=remux,
            ffmpeg_bin=ffmpeg_bin,
            parent=self,
        )
        worker.file_started.connect(self._on_file_started)
        worker.file_progress.connect(self._on_file_progress)
        worker.file_finished.connect(lambda m: self.status_message.emit(m, False))
        worker.failed.connect(self._on_dl_failed)
        worker.batch_finished.connect(self._on_batch_finished)
        worker.finished.connect(worker.deleteLater)
        self._dl_worker = worker
        worker.start()

    def cancel_download(self) -> None:
        if self._dl_worker is not None:
            self._dl_worker.cancel()
            self.dl_label.setText("Cancelling...")
            self.cancel_btn.setEnabled(False)

    def stop_active_downloads(self) -> None:
        if self._dl_worker is not None:
            self._dl_worker.cancel()
            self._dl_worker.wait(2000)
            self._dl_worker = None

    def _on_file_started(self, idx: int, total: int, filename: str) -> None:
        self.dl_label.setText(f"[{idx}/{total}] Downloading {filename}...")
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(0)

    def _on_file_progress(self, written: int, expected: int) -> None:
        if expected > 0:
            pct = min(100, int(written * 100 // expected))
            self.dl_progress.setRange(0, 100)
            self.dl_progress.setValue(pct)
            self.dl_progress.setFormat(
                f"{pct}% ({written / (1024 * 1024):.1f} / {expected / (1024 * 1024):.1f} MB)"
            )
        else:
            self.dl_progress.setRange(0, 0)
            self.dl_progress.setFormat(f"{written / (1024 * 1024):.1f} MB")

    def _on_dl_failed(self, msg: str) -> None:
        self.status_message.emit(msg, True)
        if "cancelled" not in msg.lower():
            QMessageBox.warning(self, "Download Error", msg)

    def _on_batch_finished(self, saved: int, total: int) -> None:
        self._dl_worker = None
        self.search_btn.setEnabled(True)
        self.download_btn.setEnabled(bool(self._clips))
        self.cancel_btn.setEnabled(False)
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(100 if saved == total and total > 0 else 0)
        self.dl_progress.setFormat("%p%")
        self.dl_label.setText(f"Completed: {saved}/{total} clip(s) saved.")
        self.status_message.emit(f"Export complete: {saved}/{total} clip(s) saved.", False)
