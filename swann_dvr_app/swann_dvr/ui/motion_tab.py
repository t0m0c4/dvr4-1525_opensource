"""Motion Detection, Alarm Actions, and Arming Schedule tab (from qt_alarms)."""

from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import (
    DAY_NAMES,
    STANDARD_TOGGLE_METHODS,
    DvrClient,
    MotionConfig,
    NotificationItem,
    ScheduleConfig,
    ScheduleRange,
    TriggerConfig,
    row_mask_for_cols,
)
from .workers import WorkerManager


class MotionGridWidget(QWidget):
    """Interactive 15x22 motion zone grid painted over a live camera snapshot."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(440, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._rows = 15
        self._cols = 22
        self._masks: List[int] = [0] * self._rows
        self._background = QPixmap()
        self._dragging = False
        self._paint_value = True

    def set_grid_size(self, rows: int, cols: int) -> None:
        self._rows = max(1, rows)
        self._cols = max(1, min(32, cols))
        self._masks = [0] * self._rows
        self.update()

    def set_row_masks(self, masks: List[int]) -> None:
        full = row_mask_for_cols(self._cols)
        self._masks = [
            (masks[r] & full) if r < len(masks) else 0 for r in range(self._rows)
        ]
        self.update()

    def row_masks(self) -> List[int]:
        return list(self._masks)

    def set_background_image(self, pixmap: QPixmap) -> None:
        self._background = pixmap
        self.update()

    def set_all_cells(self, enabled: bool) -> None:
        val = row_mask_for_cols(self._cols) if enabled else 0
        self._masks = [val] * self._rows
        self.update()

    def _grid_rect(self) -> QRect:
        outer = self.rect().adjusted(2, 2, -2, -2)
        if self._background.isNull():
            return outer
        fitted = self._background.size().scaled(
            outer.size(), Qt.AspectRatioMode.KeepAspectRatio
        )
        x = outer.x() + (outer.width() - fitted.width()) // 2
        y = outer.y() + (outer.height() - fitted.height()) // 2
        return QRect(QPoint(x, y), fitted)

    def _cell_at(self, pos: QPoint) -> Optional[Tuple[int, int]]:
        gr = self._grid_rect()
        if not gr.contains(pos) or gr.width() <= 0 or gr.height() <= 0:
            return None
        col = max(0, min(self._cols - 1, (pos.x() - gr.x()) * self._cols // gr.width()))
        row = max(0, min(self._rows - 1, (pos.y() - gr.y()) * self._rows // gr.height()))
        return row, col

    def _set_cell(self, row: int, col: int, enabled: bool) -> None:
        if not (0 <= row < self._rows and 0 <= col < self._cols):
            return
        bit = 1 << col
        if enabled:
            self._masks[row] |= bit
        else:
            self._masks[row] &= ~bit
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(18, 20, 24))

        gr = self._grid_rect()
        if not self._background.isNull():
            painter.drawPixmap(gr, self._background)
        else:
            painter.fillRect(gr, QColor(34, 38, 46))

        cw = gr.width() / float(self._cols)
        ch = gr.height() / float(self._rows)

        active_brush = QBrush(QColor(220, 50, 50, 95))
        line_pen = QPen(QColor(255, 255, 255, 70), 1)

        for r in range(self._rows):
            mask = self._masks[r] if r < len(self._masks) else 0
            for c in range(self._cols):
                cell = QRectF(gr.x() + c * cw, gr.y() + r * ch, cw, ch)
                if (mask & (1 << c)) != 0:
                    painter.fillRect(cell, active_brush)
                painter.setPen(line_pen)
                painter.drawRect(cell)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        hit = self._cell_at(event.position().toPoint())
        if hit is not None:
            r, c = hit
            is_active = (self._masks[r] & (1 << c)) != 0
            self._paint_value = not is_active
            self._dragging = True
            self._set_cell(r, c, self._paint_value)

    def mouseMoveEvent(self, event) -> None:
        if not self._dragging:
            super().mouseMoveEvent(event)
            return
        hit = self._cell_at(event.position().toPoint())
        if hit is not None:
            self._set_cell(hit[0], hit[1], self._paint_value)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
        super().mouseReleaseEvent(event)


class MotionTab(QWidget):
    """Motion detection zone grid, alarm actions, and 7-day arming schedule."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._loaded_once = False

        self._current_motion = MotionConfig()
        self._current_trigger = TriggerConfig()
        self._current_schedule = ScheduleConfig()

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Top bar
        top = QHBoxLayout()
        top.addWidget(QLabel("Camera:", self))

        self.channel_box = QComboBox(self)
        for cam in self._config.cameras:
            self.channel_box.addItem(f"Camera {cam}", cam)
        self.channel_box.currentIndexChanged.connect(self.load_all_for_current_channel)
        top.addWidget(self.channel_box)

        self.reload_btn = QPushButton("Reload", self)
        self.reload_btn.clicked.connect(self.load_all_for_current_channel)
        top.addWidget(self.reload_btn)

        self.snap_btn = QPushButton("Refresh Snapshot", self)
        self.snap_btn.clicked.connect(self.load_snapshot)
        top.addWidget(self.snap_btn)

        top.addStretch(1)

        self.save_btn = QPushButton("Apply Changes", self)
        self.save_btn.setProperty("role", "primary")
        self.save_btn.clicked.connect(self.save_motion_and_trigger)
        top.addWidget(self.save_btn)

        root.addLayout(top)

        # Main split: left = motion grid, right = controls
        body = QHBoxLayout()

        left_box = QGroupBox("Motion Zone Grid (click or drag to toggle cells)", self)
        left_layout = QVBoxLayout(left_box)
        self.grid = MotionGridWidget(left_box)
        left_layout.addWidget(self.grid, 1)

        grid_tools = QHBoxLayout()
        select_all_btn = QPushButton("Select All", left_box)
        select_all_btn.clicked.connect(lambda: self.grid.set_all_cells(True))
        clear_all_btn = QPushButton("Clear All", left_box)
        clear_all_btn.clicked.connect(lambda: self.grid.set_all_cells(False))
        grid_tools.addWidget(select_all_btn)
        grid_tools.addWidget(clear_all_btn)
        grid_tools.addStretch(1)
        left_layout.addLayout(grid_tools)
        body.addWidget(left_box, 3)

        right_scroll = QScrollArea(self)
        right_scroll.setWidgetResizable(True)
        right_scroll.setMinimumWidth(360)
        right_panel = QWidget(right_scroll)
        right_layout = QVBoxLayout(right_panel)

        # Detection settings
        detect_group = QGroupBox("Motion Detection", right_panel)
        detect_form = QFormLayout(detect_group)
        self.motion_enabled = QCheckBox("Enable motion detection", detect_group)
        detect_form.addRow(self.motion_enabled)

        sens_row = QHBoxLayout()
        self.sens_slider = QSlider(Qt.Orientation.Horizontal, detect_group)
        self.sens_slider.setRange(0, 100)
        self.sens_spin = QSpinBox(detect_group)
        self.sens_spin.setRange(0, 100)
        self.sens_slider.valueChanged.connect(self.sens_spin.setValue)
        self.sens_spin.valueChanged.connect(self.sens_slider.setValue)
        sens_row.addWidget(self.sens_slider, 1)
        sens_row.addWidget(self.sens_spin)
        detect_form.addRow("Sensitivity:", sens_row)
        right_layout.addWidget(detect_group)

        # Alarm actions
        action_group = QGroupBox("Motion Alarm Actions", right_panel)
        action_layout = QVBoxLayout(action_group)

        methods_grid = QGridLayout()
        self.vmd_beep = QCheckBox("Audible Beep (DVR Buzzer)", action_group)
        self.vmd_monitor = QCheckBox("Full-Screen Monitor Alarm", action_group)
        self.vmd_email = QCheckBox("Send Email", action_group)
        self.vmd_ftp = QCheckBox("Upload to FTP", action_group)
        self.vmd_center = QCheckBox("Notify Center", action_group)

        methods_grid.addWidget(self.vmd_beep, 0, 0)
        methods_grid.addWidget(self.vmd_monitor, 0, 1)
        methods_grid.addWidget(self.vmd_email, 1, 0)
        methods_grid.addWidget(self.vmd_ftp, 1, 1)
        methods_grid.addWidget(self.vmd_center, 2, 0)
        action_layout.addLayout(methods_grid)

        action_layout.addWidget(QLabel("Trigger recording on:", action_group))
        rec_row = QHBoxLayout()
        self.vmd_record_boxes: List[Tuple[int, QCheckBox]] = []
        for cam in self._config.cameras:
            cb = QCheckBox(f"Cam {cam}", action_group)
            self.vmd_record_boxes.append((cam, cb))
            rec_row.addWidget(cb)
        rec_row.addStretch(1)
        action_layout.addLayout(rec_row)
        right_layout.addWidget(action_group)

        # Arming schedule
        sched_group = QGroupBox(
            "Arming Schedule (HH:MM:SS, 24:00:00 = end of day)", right_panel
        )
        sched_layout = QVBoxLayout(sched_group)
        sched_grid = QGridLayout()
        sched_grid.addWidget(QLabel("Day", sched_group), 0, 0)
        sched_grid.addWidget(QLabel("Start", sched_group), 0, 1)
        sched_grid.addWidget(QLabel("End", sched_group), 0, 2)

        self.day_enabled: List[QCheckBox] = []
        self.day_start: List[QLineEdit] = []
        self.day_end: List[QLineEdit] = []
        for i, day_name in enumerate(DAY_NAMES):
            day_cb = QCheckBox(day_name, sched_group)
            start_edit = QLineEdit("00:00:00", sched_group)
            end_edit = QLineEdit("24:00:00", sched_group)
            start_edit.setMaximumWidth(90)
            end_edit.setMaximumWidth(90)
            day_cb.toggled.connect(start_edit.setEnabled)
            day_cb.toggled.connect(end_edit.setEnabled)

            self.day_enabled.append(day_cb)
            self.day_start.append(start_edit)
            self.day_end.append(end_edit)

            sched_grid.addWidget(day_cb, i + 1, 0)
            sched_grid.addWidget(start_edit, i + 1, 1)
            sched_grid.addWidget(end_edit, i + 1, 2)

        sched_layout.addLayout(sched_grid)

        sched_btns = QHBoxLayout()
        all_day_btn = QPushButton("All 24/7", sched_group)
        all_day_btn.clicked.connect(self._set_all_247)
        copy_mon_btn = QPushButton("Copy Mon → All", sched_group)
        copy_mon_btn.clicked.connect(self._copy_mon_to_all)
        sched_btns.addWidget(all_day_btn)
        sched_btns.addWidget(copy_mon_btn)
        sched_btns.addStretch(1)
        sched_layout.addLayout(sched_btns)
        right_layout.addWidget(sched_group)

        right_layout.addStretch(1)
        right_scroll.setWidget(right_panel)
        body.addWidget(right_scroll, 2)

        root.addLayout(body, 1)

    def current_channel(self) -> int:
        data = self.channel_box.currentData()
        return int(data) if data is not None else 1

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        if self._loaded_once:
            self.load_all_for_current_channel()

    def on_tab_activated(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.load_all_for_current_channel()

    def _set_all_247(self) -> None:
        for i in range(7):
            self.day_enabled[i].setChecked(True)
            self.day_start[i].setText("00:00:00")
            self.day_end[i].setText("24:00:00")

    def _copy_mon_to_all(self) -> None:
        en = self.day_enabled[0].isChecked()
        s = self.day_start[0].text()
        e = self.day_end[0].text()
        for i in range(1, 7):
            self.day_enabled[i].setChecked(en)
            self.day_start[i].setText(s)
            self.day_end[i].setText(e)

    def load_all_for_current_channel(self) -> None:
        ch = self.current_channel()
        self.status_message.emit(f"Loading Camera {ch} motion & schedule...", False)
        self.reload_btn.setEnabled(False)

        def _fetch():
            client = DvrClient(self._config)
            motion = client.get_motion(ch)
            trigger = client.get_trigger(f"VMD-{ch}")
            schedule = client.get_schedule(ch)
            snap_bytes = None
            try:
                snap_bytes = client.get_snapshot(ch * 100 + 1, timeout=5.0)
            except Exception:
                pass
            return ch, motion, trigger, schedule, snap_bytes

        def _done(result):
            res_ch, motion, trigger, schedule, snap_bytes = result
            if res_ch != self.current_channel():
                return
            self._current_motion = motion
            self._current_trigger = trigger
            self._current_schedule = schedule
            self._populate_motion_ui(motion)
            self._populate_trigger_ui(trigger)
            self._populate_schedule_ui(schedule)
            if snap_bytes:
                pix = QPixmap()
                if pix.loadFromData(snap_bytes, "JPEG"):
                    self.grid.set_background_image(pix)
            else:
                self.grid.set_background_image(QPixmap())
            self.status_message.emit(f"Loaded Camera {res_ch} motion & alarm settings", False)

        def _err(msg: str):
            self.status_message.emit(f"Failed to load Camera {ch} motion settings: {msg}", True)

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.reload_btn.setEnabled(True),
        )

    def load_snapshot(self) -> None:
        ch = self.current_channel()
        self.snap_btn.setEnabled(False)

        def _fetch():
            return ch, DvrClient(self._config).get_snapshot(ch * 100 + 1, timeout=5.0)

        def _done(result):
            res_ch, data = result
            if res_ch != self.current_channel():
                return
            pix = QPixmap()
            if pix.loadFromData(data, "JPEG"):
                self.grid.set_background_image(pix)
                self.status_message.emit(f"Refreshed Camera {res_ch} snapshot", False)

        def _err(msg: str):
            self.grid.set_background_image(QPixmap())
            self.status_message.emit(f"Snapshot error: {msg}", True)

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.snap_btn.setEnabled(True),
        )

    def _populate_motion_ui(self, cfg: MotionConfig) -> None:
        self.motion_enabled.setChecked(cfg.enabled)
        self.sens_spin.setValue(cfg.sensitivity)
        self.grid.set_grid_size(cfg.rows, cfg.cols)
        self.grid.set_row_masks(cfg.row_masks)

    def _populate_trigger_ui(self, cfg: TriggerConfig) -> None:
        self.vmd_beep.setChecked(cfg.has_method("beep"))
        self.vmd_monitor.setChecked(cfg.has_method("monitorAlarm"))
        self.vmd_email.setChecked(cfg.has_method("email"))
        self.vmd_ftp.setChecked(cfg.has_method("FTP"))
        self.vmd_center.setChecked(cfg.has_method("center"))
        for cam, cb in self.vmd_record_boxes:
            cb.setChecked(cfg.has_record_channel(cam))

    def _populate_schedule_ui(self, cfg: ScheduleConfig) -> None:
        for i in range(min(7, len(cfg.days))):
            d = cfg.days[i]
            self.day_enabled[i].setChecked(d.enabled)
            self.day_start[i].setText(d.begin_time)
            self.day_end[i].setText(d.end_time)
            self.day_start[i].setEnabled(d.enabled)
            self.day_end[i].setEnabled(d.enabled)

    def save_motion_and_trigger(self) -> None:
        ch = self.current_channel()

        motion = MotionConfig(
            channel=ch,
            enabled=self.motion_enabled.isChecked(),
            sensitivity=self.sens_spin.value(),
            rows=self._current_motion.rows,
            cols=self._current_motion.cols,
            row_masks=self.grid.row_masks(),
        )

        # Preserve unrecognized/IO notifications
        kept_notifs = [
            n
            for n in self._current_trigger.notifications
            if n.method not in STANDARD_TOGGLE_METHODS
        ]
        for nid, method, cb in (
            ("beep", "beep", self.vmd_beep),
            ("monitorAlarm", "monitorAlarm", self.vmd_monitor),
            ("email", "email", self.vmd_email),
            ("FTP", "FTP", self.vmd_ftp),
            ("center", "center", self.vmd_center),
        ):
            if cb.isChecked():
                kept_notifs.append(NotificationItem(id=nid, method=method))

        for cam, cb in self.vmd_record_boxes:
            if cb.isChecked():
                cam_str = str(cam)
                kept_notifs.append(
                    NotificationItem(
                        id=f"record-{cam_str}",
                        method="record",
                        extra_tag="videoInputID",
                        extra_value=cam_str,
                    )
                )

        trigger = TriggerConfig(
            id=f"VMD-{ch}",
            event_type="VMD",
            video_input_channel_id=ch,
            notifications=kept_notifs,
        )

        schedule = ScheduleConfig(
            id=f"VMD_video{ch}",
            event_type="VMD",
            video_input_channel_id=ch,
            days=[
                ScheduleRange(
                    day_of_week=i + 1,
                    enabled=self.day_enabled[i].isChecked(),
                    begin_time=self.day_start[i].text().strip(),
                    end_time=self.day_end[i].text().strip(),
                )
                for i in range(7)
            ],
            holiday_ranges=list(self._current_schedule.holiday_ranges),
        )

        self.save_btn.setEnabled(False)
        self.status_message.emit(f"Saving Camera {ch} motion, alarms, and schedule...", False)

        # Sequential PUTs so the older DVR web server handles each cleanly
        def _save():
            client = DvrClient(self._config)
            client.put_motion(motion)
            client.put_trigger(trigger)
            client.put_schedule(ch, schedule)
            return motion, trigger, schedule

        def _done(result):
            m, t, s = result
            self._current_motion = m
            self._current_trigger = t
            self._current_schedule = s
            self.status_message.emit(
                f"Saved Camera {ch} motion, alarms, and arming schedule.", False
            )

        def _err(msg: str):
            self.status_message.emit(f"Error saving Camera {ch}: {msg}", True)
            QMessageBox.warning(self, "Save Error", f"Failed to save Camera {ch} settings:\n{msg}")

        self._workers.run(
            _save,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.save_btn.setEnabled(True),
        )
