"""Live camera viewer tab (1, 2, or 4 cameras; QtMultimedia RTSP, FFmpeg pipe, or Snapshot)."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from typing import List, Optional, Tuple

from PySide6.QtCore import QElapsedTimer, QEvent, QRect, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtMultimedia import QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget

    HAS_QT_MULTIMEDIA = True
except Exception:
    QMediaPlayer = None  # type: ignore[assignment]
    QVideoWidget = None  # type: ignore[assignment]
    HAS_QT_MULTIMEDIA = False

from ..config import DvrConfig
from ..dvr_client import DvrClient, channel_id, rtsp_url
from ..web_server import FfmpegCameraWorker

RECONNECT_BASE_MS = 2000
RECONNECT_MAX_MS = 5000
START_STAGGER_MS = 180
WATCHDOG_INTERVAL_MS = 1000
FRAME_TIMEOUT_MS = 10000

MODE_QT_RTSP = "qt_rtsp"
MODE_FFMPEG_PIPE = "ffmpeg_pipe"
MODE_SNAPSHOT = "snapshot"


class ImageCanvas(QWidget):
    """Low-overhead video canvas that draws QImage directly without per-frame QPixmap copies."""

    double_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._image: Optional[QImage] = None
        self._message = "No signal"
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(160, 120)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_image(self, image: QImage) -> None:
        self._image = image
        self._message = ""
        self.update()

    def set_message(self, message: str) -> None:
        self._image = None
        self._message = message
        self.update()

    def latest_image(self) -> Optional[QImage]:
        return self._image

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(14, 16, 20))
        if self._image is not None and not self._image.isNull():
            fitted = self._image.size().scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio
            )
            x = (self.width() - fitted.width()) // 2
            y = (self.height() - fitted.height()) // 2
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(QRect(x, y, fitted.width(), fitted.height()), self._image)
        elif self._message:
            painter.setPen(QColor(140, 147, 163))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._message)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _LatestFrameMixin:
    """Coalesces decoded frames so the GUI thread always paints the newest frame with zero backlog."""

    def _init_frame_slot(self) -> None:
        self._frame_lock = threading.Lock()
        self._pending_image: Optional[QImage] = None
        self._pending_jpeg: Optional[bytes] = None
        self._notify_pending = False

    def _publish_frame(self, img: QImage, raw_jpeg: bytes) -> None:
        should_emit = False
        with self._frame_lock:
            self._pending_image = img
            self._pending_jpeg = raw_jpeg
            if not self._notify_pending:
                self._notify_pending = True
                should_emit = True
        if should_emit:
            self.frame_available.emit()  # type: ignore[attr-defined]

    def take_latest_frame(self) -> Tuple[Optional[QImage], Optional[bytes]]:
        with self._frame_lock:
            self._notify_pending = False
            img = self._pending_image
            raw = self._pending_jpeg
            self._pending_image = None
            return img, raw


class SnapshotPollWorker(_LatestFrameMixin, QThread):
    """Continuously polls HTTP JPEG snapshots for a camera channel."""

    frame_available = Signal()
    status_changed = Signal(str)

    def __init__(self, config: DvrConfig, ch: int, parent=None):
        super().__init__(parent)
        self._init_frame_slot()
        self._config = config
        self._ch = ch
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        client = DvrClient(self._config)
        interval_sec = max(0.1, self._config.snapshot_interval_ms / 1000.0)
        self.status_changed.emit(f"Snapshot ({self._ch})...")

        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                data = client.get_snapshot(self._ch, timeout=5.0)
                img = QImage.fromData(data, "JPEG")
                if not img.isNull():
                    self._publish_frame(img, data)
                    self.status_changed.emit(f"Live Snapshot ({self._ch})")
                else:
                    self.status_changed.emit(f"Invalid JPEG ({self._ch})")
            except Exception as exc:
                self.status_changed.emit(f"Error ({self._ch}): {exc.__class__.__name__}")
                self._stop_event.wait(1.5)
                continue

            elapsed = time.monotonic() - t0
            self._stop_event.wait(max(0.0, interval_sec - elapsed))


class FfmpegPipeWorker(_LatestFrameMixin, QThread):
    """Low-latency FFmpeg RTSP-over-TCP -> MJPEG pipe worker with frame coalescing."""

    frame_available = Signal()
    status_changed = Signal(str)

    def __init__(self, config: DvrConfig, cam: int, ch: int, ffmpeg_bin: str, parent=None):
        super().__init__(parent)
        self._init_frame_slot()
        self._cam = cam
        self._ch = ch
        self._worker = FfmpegCameraWorker(
            cam=cam,
            url=rtsp_url(config, ch),
            ffmpeg_bin=ffmpeg_bin,
            fps=0,  # Native passthrough framerate for minimal latency
            quality=5,
            stall_timeout=9.0,
        )

    def stop(self) -> None:
        self._worker.stop()

    def run(self) -> None:
        self.status_changed.emit(f"Starting FFmpeg ({self._ch})...")
        self._worker.start()
        last_seq = -1
        last_status_ts = 0.0
        try:
            while not self._worker.is_stopped():
                seq, frame = self._worker.wait_for_frame(last_seq, timeout=0.5)
                if self._worker.is_stopped():
                    break
                if frame is not None and seq != last_seq:
                    last_seq = seq
                    img = QImage.fromData(frame, "JPEG")
                    if not img.isNull():
                        self._publish_frame(img, frame)

                now = time.monotonic()
                if now - last_status_ts >= 1.0:
                    last_status_ts = now
                    st = self._worker.status()
                    state = st["state"]
                    if state == "live":
                        self.status_changed.emit(f"Live FFmpeg ({self._ch}) {st['fps']:.1f} fps")
                    elif st["last_error"]:
                        self.status_changed.emit(f"{state.title()} ({self._ch}): {st['last_error'][:40]}")
                    else:
                        self.status_changed.emit(f"{state.title()} ({self._ch})...")
        finally:
            self._worker.stop()


class CameraTile(QWidget):
    """Single camera slot with header controls and multi-backend video output."""

    double_clicked = Signal(int)
    snapshot_saved = Signal(str)

    def __init__(self, slot_index: int, initial_cam: int, config: DvrConfig, parent=None):
        super().__init__(parent)
        self.slot_index = slot_index
        self._config = config
        self._active = False
        self._substream = True
        self._mode = MODE_QT_RTSP if HAS_QT_MULTIMEDIA else MODE_SNAPSHOT
        self._retry_count = 0
        self._saw_frame = False
        self._last_jpeg: Optional[bytes] = None
        self._thread_worker: Optional[QThread] = None
        self._retired_workers: set[QThread] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        header_widget = QWidget(self)
        header_widget.setStyleSheet("background-color: #22262e; border-radius: 3px;")
        header = QHBoxLayout(header_widget)
        header.setContentsMargins(6, 3, 6, 3)
        header.setSpacing(6)

        self.cam_box = QComboBox(header_widget)
        self._populate_cameras(initial_cam)
        self.cam_box.currentIndexChanged.connect(self._on_cam_changed)

        self.status_label = QLabel("Idle", header_widget)
        self.status_label.setStyleSheet("color: #b8bfcc; font-size: 11px;")

        self.snap_btn = QPushButton("Snap", header_widget)
        self.snap_btn.setToolTip("Save a snapshot of this camera to disk")
        self.snap_btn.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        self.snap_btn.clicked.connect(self._save_snapshot)

        self.reconnect_btn = QPushButton("↻", header_widget)
        self.reconnect_btn.setToolTip("Reconnect stream")
        self.reconnect_btn.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        self.reconnect_btn.clicked.connect(self._on_reconnect_clicked)

        header.addWidget(self.cam_box)
        header.addStretch(1)
        header.addWidget(self.status_label)
        header.addWidget(self.snap_btn)
        header.addWidget(self.reconnect_btn)

        self.stack = QStackedWidget(self)
        self.stack.setMinimumSize(160, 120)

        self.image_canvas = ImageCanvas(self.stack)
        self.image_canvas.double_clicked.connect(
            lambda: self.double_clicked.emit(self.slot_index)
        )

        self.video_widget = None
        self.player = None
        if HAS_QT_MULTIMEDIA:
            self.video_widget = QVideoWidget(self.stack)
            self.video_widget.setStyleSheet("background-color: #0e1014;")
            self.video_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            self.video_widget.installEventFilter(self)
            self.stack.addWidget(self.video_widget)  # index 0
            self.stack.addWidget(self.image_canvas)  # index 1

            self.player = QMediaPlayer(self)
            self.player.setVideoOutput(self.video_widget)
            self.player.errorOccurred.connect(self._on_rtsp_error)
            self.player.mediaStatusChanged.connect(self._on_media_status_changed)
            self.player.playbackStateChanged.connect(self._on_playback_state_changed)

            sink = self.video_widget.videoSink()
            if sink is not None:
                sink.videoFrameChanged.connect(self._on_video_frame)
        else:
            self.stack.addWidget(self.image_canvas)

        layout.addWidget(header_widget)
        layout.addWidget(self.stack, 1)

        self._frame_timer = QElapsedTimer()

        self._start_timer = QTimer(self)
        self._start_timer.setSingleShot(True)
        self._start_timer.timeout.connect(self._begin_active_mode)

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._on_reconnect_timer)

        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setInterval(WATCHDOG_INTERVAL_MS)
        self._watchdog_timer.timeout.connect(self._check_watchdog)

    def _populate_cameras(self, selected_cam: int) -> None:
        self.cam_box.blockSignals(True)
        self.cam_box.clear()
        for cam in self._config.cameras:
            self.cam_box.addItem(f"Camera {cam}", cam)
        idx = self.cam_box.findData(selected_cam)
        if idx >= 0:
            self.cam_box.setCurrentIndex(idx)
        self.cam_box.blockSignals(False)

    def update_config(self, config: DvrConfig) -> None:
        cur = self.current_camera()
        self._config = config
        self._populate_cameras(cur)

    def current_camera(self) -> int:
        data = self.cam_box.currentData()
        return int(data) if data is not None else 1

    def set_camera(self, cam: int, restart: bool = False) -> None:
        idx = self.cam_box.findData(cam)
        if idx < 0:
            return
        prev = self.cam_box.blockSignals(not restart)
        self.cam_box.setCurrentIndex(idx)
        self.cam_box.blockSignals(prev)

    def channel_id(self) -> int:
        return channel_id(self.current_camera(), self._substream)

    def start_stream(self, substream: bool, mode: str, delay_ms: int = 0) -> None:
        self.stop_stream()
        self._active = True
        self._substream = substream
        self._mode = mode
        self._retry_count = 0

        if delay_ms > 0:
            if mode == MODE_QT_RTSP and self.video_widget is not None:
                self.stack.setCurrentWidget(self.video_widget)
            else:
                self.stack.setCurrentWidget(self.image_canvas)
                self.image_canvas.set_message(f"Connecting Camera {self.current_camera()}...")
            self.status_label.setText(f"Connecting ({self.channel_id()})...")
            self._start_timer.start(delay_ms)
            return

        self._begin_active_mode()

    def _begin_active_mode(self) -> None:
        if not self._active:
            return
        if self._mode == MODE_QT_RTSP and self.player is not None and self.video_widget is not None:
            self._start_qt_rtsp()
        elif self._mode == MODE_FFMPEG_PIPE:
            self._start_ffmpeg_pipe()
        else:
            self._start_snapshot_poll()

    def stop_stream(self) -> None:
        self._active = False
        self._saw_frame = False
        self._start_timer.stop()
        self._reconnect_timer.stop()
        self._watchdog_timer.stop()

        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())

        worker = self._thread_worker
        self._thread_worker = None
        if worker is not None:
            try:
                worker.frame_available.disconnect(self._on_thread_frame)  # type: ignore[attr-defined]
                worker.status_changed.disconnect(self._on_thread_status)  # type: ignore[attr-defined]
            except (RuntimeError, TypeError):
                pass
            worker.stop()  # type: ignore[attr-defined]
            if not worker.wait(1200):
                self._retired_workers.add(worker)
                worker.finished.connect(lambda w=worker: self._retired_workers.discard(w))

        self._last_jpeg = None
        self.image_canvas.set_message("Stopped")
        self.status_label.setText("Stopped")

    def _start_qt_rtsp(self) -> None:
        assert self.player is not None and self.video_widget is not None
        ch = self.channel_id()
        self._saw_frame = False
        self.stack.setCurrentWidget(self.video_widget)
        self._reconnect_timer.stop()

        self.player.stop()
        self.player.setSource(QUrl())

        if self._retry_count > 0:
            self.status_label.setText(f"Reconnecting RTSP ({ch}) #{self._retry_count}...")
        else:
            self.status_label.setText(f"Connecting RTSP ({ch})...")

        self._frame_timer.restart()
        self._watchdog_timer.start()
        self.player.setSource(QUrl(rtsp_url(self._config, ch)))
        self.player.play()

    def _start_ffmpeg_pipe(self) -> None:
        ffmpeg_bin = self._config.resolved_ffmpeg()
        if not ffmpeg_bin:
            self.stack.setCurrentWidget(self.image_canvas)
            self.image_canvas.set_message(
                "ffmpeg not found.\nConfigure path in Settings or switch mode."
            )
            self.status_label.setText("ffmpeg missing")
            return

        self.stack.setCurrentWidget(self.image_canvas)
        self.image_canvas.set_message(f"Starting FFmpeg Camera {self.current_camera()}...")

        worker = FfmpegPipeWorker(
            self._config, self.current_camera(), self.channel_id(), ffmpeg_bin, self
        )
        worker.frame_available.connect(self._on_thread_frame)
        worker.status_changed.connect(self._on_thread_status)
        worker.finished.connect(worker.deleteLater)
        self._thread_worker = worker
        worker.start()

    def _start_snapshot_poll(self) -> None:
        self.stack.setCurrentWidget(self.image_canvas)
        self.image_canvas.set_message(f"Connecting Camera {self.current_camera()}...")

        worker = SnapshotPollWorker(self._config, self.channel_id(), self)
        worker.frame_available.connect(self._on_thread_frame)
        worker.status_changed.connect(self._on_thread_status)
        worker.finished.connect(worker.deleteLater)
        self._thread_worker = worker
        worker.start()

    def _on_video_frame(self, frame) -> None:
        if not self._active or self._mode != MODE_QT_RTSP or not frame.isValid():
            return
        self._frame_timer.restart()
        if not self._saw_frame:
            self._saw_frame = True
            self._retry_count = 0
            self.status_label.setText(f"Live RTSP ({self.channel_id()})")

    def _on_rtsp_error(self, _error, error_string: str) -> None:
        detail = error_string or "Stream error"
        self._schedule_reconnect(detail)

    def _on_media_status_changed(self, status) -> None:
        if not self._active or self._mode != MODE_QT_RTSP or QMediaPlayer is None:
            return
        ch = self.channel_id()
        ms = QMediaPlayer.MediaStatus
        if status in (ms.LoadingMedia, ms.BufferingMedia):
            if not self._saw_frame:
                self.status_label.setText(f"Buffering RTSP ({ch})...")
        elif status == ms.BufferedMedia:
            if self._saw_frame:
                self.status_label.setText(f"Live RTSP ({ch})")
        elif status == ms.StalledMedia:
            self.status_label.setText(f"Stalled RTSP ({ch})...")
        elif status == ms.EndOfMedia:
            self._schedule_reconnect("Stream ended")
        elif status == ms.InvalidMedia:
            self._schedule_reconnect("Invalid stream")

    def _on_playback_state_changed(self, state) -> None:
        if not self._active or self._mode != MODE_QT_RTSP or QMediaPlayer is None:
            return
        if state == QMediaPlayer.PlaybackState.PlayingState and self._saw_frame:
            self.status_label.setText(f"Live RTSP ({self.channel_id()})")

    def _schedule_reconnect(self, reason: str) -> None:
        if not self._active or self._mode != MODE_QT_RTSP or self._reconnect_timer.isActive():
            return
        self._saw_frame = False
        self._watchdog_timer.stop()
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())

        self._retry_count += 1
        delay = min(RECONNECT_BASE_MS + (self._retry_count - 1) * 750, RECONNECT_MAX_MS)
        self.status_label.setText(
            f"{reason} ({self.channel_id()}) — retry #{self._retry_count}..."
        )
        self._reconnect_timer.start(delay)

    def _on_reconnect_timer(self) -> None:
        if self._active and self._mode == MODE_QT_RTSP:
            self._start_qt_rtsp()

    def _check_watchdog(self) -> None:
        if not self._active or self._mode != MODE_QT_RTSP or self._reconnect_timer.isActive():
            return
        if self._frame_timer.elapsed() > FRAME_TIMEOUT_MS:
            self._schedule_reconnect("Stream stalled" if self._saw_frame else "RTSP timeout")

    def _on_thread_frame(self) -> None:
        worker = self._thread_worker
        if self.sender() is not worker or worker is None:
            return
        img, raw_jpeg = worker.take_latest_frame()  # type: ignore[attr-defined]
        if img is not None:
            self._last_jpeg = raw_jpeg
            self.image_canvas.set_image(img)

    def _on_thread_status(self, text: str) -> None:
        if self.sender() is self._thread_worker:
            self.status_label.setText(text)

    def _on_cam_changed(self) -> None:
        if self._active:
            self.start_stream(self._substream, self._mode)

    def _on_reconnect_clicked(self) -> None:
        if self._active:
            self.start_stream(self._substream, self._mode)

    def _save_snapshot(self) -> None:
        ch = self.channel_id()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_dir = self._config.export_dir
        os.makedirs(default_dir, exist_ok=True)
        default_path = os.path.join(default_dir, f"cam{self.current_camera()}_{ts}.jpg")

        path, _ = QFileDialog.getSaveFileName(
            self,
            f"Save Camera {self.current_camera()} Snapshot",
            default_path,
            "JPEG Images (*.jpg *.jpeg);;PNG Images (*.png)",
        )
        if not path:
            return

        if self._mode == MODE_QT_RTSP and self.video_widget is not None:
            sink = self.video_widget.videoSink()
            if sink is not None:
                vf = sink.videoFrame()
                if vf.isValid():
                    img = vf.toImage()
                    if not img.isNull() and img.save(path):
                        self.snapshot_saved.emit(f"Saved snapshot: {path}")
                        return

        if self._last_jpeg and path.lower().endswith((".jpg", ".jpeg")):
            with open(path, "wb") as fh:
                fh.write(self._last_jpeg)
            self.snapshot_saved.emit(f"Saved snapshot: {path}")
            return

        latest = self.image_canvas.latest_image()
        if latest is not None and not latest.isNull() and latest.save(path):
            self.snapshot_saved.emit(f"Saved snapshot: {path}")
            return

        try:
            data = DvrClient(self._config).get_snapshot(ch, timeout=5.0)
            with open(path, "wb") as fh:
                fh.write(data)
            self.snapshot_saved.emit(f"Saved snapshot: {path}")
        except Exception as exc:
            self.snapshot_saved.emit(f"Snapshot failed: {exc}")

    def eventFilter(self, watched, event) -> bool:
        if watched is self.video_widget and event.type() == QEvent.Type.MouseButtonDblClick:
            if event.button() == Qt.MouseButton.LeftButton:
                self.double_clicked.emit(self.slot_index)
                return True
        return super().eventFilter(watched, event)


class LiveViewTab(QWidget):
    """Main Live View tab replicating qt_viewer + dvr_viewer.py with extra backends."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._layout_count = 4
        self._prev_layout_count = 4
        self._prev_slot0_cam = 1
        self._paused = False
        self._started_once = False

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(8)

        bar.addWidget(QLabel("Layout:", self))
        self.layout_group = QButtonGroup(self)
        for count in (1, 2, 4):
            btn = QPushButton("1 Cam" if count == 1 else f"{count} Cams", self)
            btn.setCheckable(True)
            self.layout_group.addButton(btn, count)
            bar.addWidget(btn)
        self.layout_group.idClicked.connect(self.set_layout_count)

        bar.addSpacing(8)
        bar.addWidget(QLabel("Stream:", self))
        self.stream_box = QComboBox(self)
        self.stream_box.addItem("Sub (352x240, light)", True)
        self.stream_box.addItem("Main (704x480, HQ)", False)
        self.stream_box.currentIndexChanged.connect(self.restart_active_streams)
        bar.addWidget(self.stream_box)

        bar.addWidget(QLabel("Engine:", self))
        self.mode_box = QComboBox(self)
        if HAS_QT_MULTIMEDIA:
            self.mode_box.addItem("RTSP (Qt FFmpeg)", MODE_QT_RTSP)
        self.mode_box.addItem("RTSP (FFmpeg Pipe)", MODE_FFMPEG_PIPE)
        self.mode_box.addItem("Snapshot (HTTP JPEG)", MODE_SNAPSHOT)
        self.mode_box.currentIndexChanged.connect(self.restart_active_streams)
        bar.addWidget(self.mode_box)

        self.pause_btn = QPushButton("Pause", self)
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._on_pause_toggled)
        bar.addWidget(self.pause_btn)

        restart_btn = QPushButton("Restart All", self)
        restart_btn.clicked.connect(self.restart_active_streams)
        bar.addWidget(restart_btn)

        self.auto_pause_cb = QCheckBox("Pause when off-tab", self)
        self.auto_pause_cb.setChecked(True)
        self.auto_pause_cb.setToolTip(
            "Automatically pause live streams while using other tabs to reduce DVR & CPU load"
        )
        bar.addWidget(self.auto_pause_cb)

        bar.addStretch(1)
        hint = QLabel("Double-click any camera to zoom", self)
        hint.setStyleSheet("color: #7c8496; font-size: 11px;")
        bar.addWidget(hint)
        root.addLayout(bar)

        grid_widget = QWidget(self)
        self.grid = QGridLayout(grid_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        root.addWidget(grid_widget, 1)

        self.tiles: List[CameraTile] = []
        cams = self._config.cameras or [1, 2, 3, 4]
        for idx in range(4):
            cam = cams[idx] if idx < len(cams) else idx + 1
            tile = CameraTile(idx, cam, self._config, grid_widget)
            tile.double_clicked.connect(self.toggle_zoom)
            tile.snapshot_saved.connect(lambda msg: self.status_message.emit(msg, False))
            self.tiles.append(tile)

        self._apply_grid_layout(4, start_streams=False)

    def start_initial(self) -> None:
        if not self._started_once and not self._paused:
            self._started_once = True
            self.restart_active_streams()

    def on_tab_activated(self) -> None:
        if not self._started_once:
            self.start_initial()
        elif self.auto_pause_cb.isChecked() and not self._paused:
            self.restart_active_streams()

    def on_tab_deactivated(self) -> None:
        if self.auto_pause_cb.isChecked():
            self.stop_all_streams()

    def update_config(self, config: DvrConfig, restart: bool = True) -> None:
        self._config = config
        for tile in self.tiles:
            tile.update_config(config)
        if restart and not self._paused and self._started_once:
            self.restart_active_streams()

    def is_substream(self) -> bool:
        return bool(self.stream_box.currentData())

    def current_mode(self) -> str:
        return str(self.mode_box.currentData())

    def _on_pause_toggled(self, paused: bool) -> None:
        self._paused = paused
        self.pause_btn.setText("Resume" if paused else "Pause")
        if paused:
            self.stop_all_streams()
            self.status_message.emit("Live view paused", False)
        else:
            self._started_once = True
            self.restart_active_streams()
            self.status_message.emit("Live view resumed", False)

    def set_layout_count(self, count: int) -> None:
        self._apply_grid_layout(count, start_streams=not self._paused and self._started_once)

    def _apply_grid_layout(self, count: int, start_streams: bool) -> None:
        self._layout_count = count
        btn = self.layout_group.button(count)
        if btn is not None:
            btn.setChecked(True)

        for tile in self.tiles:
            self.grid.removeWidget(tile)
            tile.hide()
        for i in range(2):
            self.grid.setRowStretch(i, 0)
            self.grid.setColumnStretch(i, 0)

        if count == 1:
            positions = [(0, 0)]
            self.grid.setRowStretch(0, 1)
            self.grid.setColumnStretch(0, 1)
        elif count == 2:
            positions = [(0, 0), (0, 1)]
            self.grid.setRowStretch(0, 1)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 1)
        else:
            positions = [(0, 0), (0, 1), (1, 0), (1, 1)]
            for i in range(2):
                self.grid.setRowStretch(i, 1)
                self.grid.setColumnStretch(i, 1)

        mode = self.current_mode()
        sub = self.is_substream()
        for idx, tile in enumerate(self.tiles):
            if idx < count:
                r, c = positions[idx]
                self.grid.addWidget(tile, r, c)
                tile.show()
                if start_streams:
                    delay = idx * START_STAGGER_MS if mode in (MODE_QT_RTSP, MODE_FFMPEG_PIPE) else 0
                    tile.start_stream(sub, mode, delay_ms=delay)
            else:
                tile.stop_stream()

    def restart_active_streams(self) -> None:
        if self._paused:
            return
        mode = self.current_mode()
        sub = self.is_substream()
        for idx, tile in enumerate(self.tiles):
            if idx < self._layout_count:
                delay = idx * START_STAGGER_MS if mode in (MODE_QT_RTSP, MODE_FFMPEG_PIPE) else 0
                tile.start_stream(sub, mode, delay_ms=delay)
            else:
                tile.stop_stream()

    def stop_all_streams(self) -> None:
        for tile in self.tiles:
            tile.stop_stream()

    def toggle_zoom(self, slot_index: int) -> None:
        if self._layout_count > 1:
            self._prev_layout_count = self._layout_count
            self._prev_slot0_cam = self.tiles[0].current_camera()
            target_cam = self.tiles[slot_index].current_camera()
            self.tiles[0].set_camera(target_cam, restart=False)
            self.set_layout_count(1)
        else:
            self.tiles[0].set_camera(self._prev_slot0_cam, restart=False)
            self.set_layout_count(self._prev_layout_count)
