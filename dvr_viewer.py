"""
Simple Qt live viewer for Swann DVR4-1525 (1, 2, or 4 camera layouts).

Verified DVR endpoints:
  - RTSP:     rtsp://USER:PASS@DVR_IP:554/PSIA/Streaming/channels/{ch}
  - Snapshot: http://DVR_IP:85/PSIA/Streaming/channels/{ch}/picture (Digest Auth)

Dependencies:
  - Required: PySide6 (or PyQt6), requests
  - Optional: opencv-python (for smooth RTSP video; otherwise falls back to Snapshot mode)

Install:
  pip install PySide6 requests opencv-python
"""

import os
import sys
import threading
import time
from urllib.parse import quote

# Use TCP for RTSP and a 5s socket timeout so dropped streams don't hang
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

try:
    from PySide6.QtCore import Qt, QThread, Signal
    from PySide6.QtGui import QImage, QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QButtonGroup,
        QComboBox,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QMainWindow,
        QPushButton,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )
    QT_BINDING = "PySide6"
except ImportError:
    from PyQt6.QtCore import Qt, QThread, pyqtSignal as Signal
    from PyQt6.QtGui import QImage, QPixmap
    from PyQt6.QtWidgets import (
        QApplication,
        QButtonGroup,
        QComboBox,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QMainWindow,
        QPushButton,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )
    QT_BINDING = "PyQt6"

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    cv2 = None
    HAS_CV2 = False

# --- CONFIGURE THESE ---
DVR_IP = "192.168.0.228"
DVR_PORT = 85
RTSP_PORT = 554
USERNAME = "admin"
PASSWORD = "12345"
CAMERAS = [1, 2, 3, 4]
SNAPSHOT_INTERVAL_SEC = 0.25  # ~4 FPS per camera in Snapshot mode
# -----------------------


def channel_id(cam: int, substream: bool) -> int:
    return cam * 100 + (2 if substream else 1)


def rtsp_url(ch: int) -> str:
    user = quote(USERNAME, safe="")
    pwd = quote(PASSWORD, safe="")
    return f"rtsp://{user}:{pwd}@{DVR_IP}:{RTSP_PORT}/PSIA/Streaming/channels/{ch}"


def snapshot_url(ch: int) -> str:
    return f"http://{DVR_IP}:{DVR_PORT}/PSIA/Streaming/channels/{ch}/picture"


class StreamWorker(QThread):
    frame_ready = Signal(QImage)
    status_changed = Signal(str)

    def __init__(self, cam: int, substream: bool, mode: str, parent=None):
        super().__init__(parent)
        self.cam = cam
        self.substream = substream
        self.mode = mode
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        if self.mode == "rtsp" and HAS_CV2:
            self._run_rtsp()
        else:
            self._run_snapshot()

    def _run_rtsp(self):
        ch = channel_id(self.cam, self.substream)
        url = rtsp_url(ch)
        while not self._stop_event.is_set():
            self.status_changed.emit(f"Connecting RTSP ({ch})...")
            cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                self.status_changed.emit(f"RTSP failed ({ch}), retrying...")
                self._stop_event.wait(2.0)
                continue

            self.status_changed.emit(f"Live RTSP ({ch})")
            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.status_changed.emit(f"Stream lost ({ch}), reconnecting...")
                    break
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                h, w, ch_count = rgb.shape
                img = QImage(rgb.data, w, h, ch_count * w, QImage.Format.Format_RGB888).copy()
                self.frame_ready.emit(img)
            cap.release()
            if not self._stop_event.is_set():
                self._stop_event.wait(1.5)

    def _run_snapshot(self):
        ch = channel_id(self.cam, self.substream)
        url = snapshot_url(ch)
        session = requests.Session()
        session.auth = HTTPDigestAuth(USERNAME, PASSWORD)
        auth_checked = False
        self.status_changed.emit(f"Live Snapshot ({ch})")

        try:
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                try:
                    r = session.get(url, timeout=5)
                    if r.status_code == 401 and not auth_checked:
                        session.auth = HTTPBasicAuth(USERNAME, PASSWORD)
                        r = session.get(url, timeout=5)
                    auth_checked = True
                    r.raise_for_status()

                    img = QImage.fromData(r.content)
                    if not img.isNull():
                        self.frame_ready.emit(img)
                        self.status_changed.emit(f"Live Snapshot ({ch})")
                    else:
                        self.status_changed.emit(f"Bad image ({ch})")
                except requests.exceptions.RequestException as exc:
                    self.status_changed.emit(f"Error ({ch}): {exc.__class__.__name__}")
                    self._stop_event.wait(1.5)
                    continue

                elapsed = time.monotonic() - t0
                remaining = max(0.0, SNAPSHOT_INTERVAL_SEC - elapsed)
                self._stop_event.wait(remaining)
        finally:
            session.close()


class VideoLabel(QLabel):
    double_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(160, 120)
        self.setStyleSheet("background-color: #111; color: #aaa; font-size: 13px;")
        self.setText("No signal")

    def set_image(self, image: QImage):
        self._pixmap = QPixmap.fromImage(image)
        self._update_scaled()

    def clear_image(self, message: str = "No signal"):
        self._pixmap = None
        self.clear()
        self.setText(message)

    def _update_scaled(self):
        if self._pixmap is None or self._pixmap.isNull():
            return
        scaled = self._pixmap.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scaled()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class CameraTile(QWidget):
    double_clicked = Signal(int)

    def __init__(self, slot_index: int, initial_cam: int, parent=None):
        super().__init__(parent)
        self.slot_index = slot_index
        self._worker = None
        self._retired_workers = set()
        self._substream = True
        self._mode = "rtsp" if HAS_CV2 else "snapshot"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(4, 2, 4, 2)
        header.setSpacing(6)

        self.cam_box = QComboBox()
        for cam in CAMERAS:
            self.cam_box.addItem(f"Camera {cam}", cam)
        idx = self.cam_box.findData(initial_cam)
        if idx >= 0:
            self.cam_box.setCurrentIndex(idx)
        self.cam_box.currentIndexChanged.connect(self._on_cam_changed)

        self.status_label = QLabel("Idle")
        self.status_label.setStyleSheet("color: #ccc; font-size: 11px;")

        header.addWidget(self.cam_box)
        header.addStretch(1)
        header.addWidget(self.status_label)

        header_widget = QWidget()
        header_widget.setStyleSheet("background-color: #222; color: #eee;")
        header_widget.setLayout(header)

        self.video = VideoLabel()
        self.video.double_clicked.connect(lambda: self.double_clicked.emit(self.slot_index))

        layout.addWidget(header_widget)
        layout.addWidget(self.video, stretch=1)

    @property
    def current_cam(self) -> int:
        return int(self.cam_box.currentData())

    def set_cam(self, cam: int, restart: bool = False):
        idx = self.cam_box.findData(cam)
        if idx >= 0:
            self.cam_box.blockSignals(not restart)
            self.cam_box.setCurrentIndex(idx)
            self.cam_box.blockSignals(False)

    def _on_cam_changed(self):
        if self._worker is not None:
            self.start_stream(self._substream, self._mode)

    def start_stream(self, substream: bool, mode: str):
        self.stop_stream()
        self._substream = substream
        self._mode = mode
        self.video.clear_image(f"Connecting Camera {self.current_cam}...")

        worker = StreamWorker(self.current_cam, substream, mode)
        worker.frame_ready.connect(self._on_frame)
        worker.status_changed.connect(self._on_status)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def stop_stream(self):
        worker = self._worker
        self._worker = None
        if worker is not None:
            try:
                worker.frame_ready.disconnect(self._on_frame)
                worker.status_changed.disconnect(self._on_status)
            except (RuntimeError, TypeError):
                pass
            worker.stop()
            if not worker.wait(1500):
                self._retired_workers.add(worker)
                worker.finished.connect(lambda w=worker: self._retired_workers.discard(w))
        self.status_label.setText("Stopped")

    def _on_frame(self, image: QImage):
        if self.sender() is self._worker:
            self.video.set_image(image)

    def _on_status(self, text: str):
        if self.sender() is self._worker:
            self.status_label.setText(text)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Swann DVR Viewer ({DVR_IP})")
        self.resize(1024, 680)
        self.setStyleSheet("QMainWindow { background-color: #181818; }")

        self._layout_count = 4
        self._prev_layout_count = 4
        self._prev_slot0_cam = 1

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(8)

        layout_label = QLabel("View:")
        layout_label.setStyleSheet("color: #eee;")
        bar.addWidget(layout_label)

        self.layout_group = QButtonGroup(self)
        self.layout_buttons = {}
        for count in (1, 2, 4):
            btn = QPushButton(f"{count} Cam" if count == 1 else f"{count} Cams")
            btn.setCheckable(True)
            btn.setStyleSheet(
                "QPushButton { background: #333; color: #eee; padding: 4px 10px; border: 1px solid #555; }"
                "QPushButton:checked { background: #2d6cdf; border-color: #5b93f5; }"
            )
            btn.clicked.connect(lambda _checked, c=count: self.set_layout_count(c))
            self.layout_group.addButton(btn, count)
            self.layout_buttons[count] = btn
            bar.addWidget(btn)

        bar.addSpacing(12)

        stream_label = QLabel("Stream:")
        stream_label.setStyleSheet("color: #eee;")
        bar.addWidget(stream_label)

        self.stream_box = QComboBox()
        self.stream_box.addItem("Sub (352x240, light)", True)
        self.stream_box.addItem("Main (704x480, HQ)", False)
        self.stream_box.currentIndexChanged.connect(self.restart_active_streams)
        bar.addWidget(self.stream_box)

        mode_label = QLabel("Mode:")
        mode_label.setStyleSheet("color: #eee;")
        bar.addWidget(mode_label)

        self.mode_box = QComboBox()
        if HAS_CV2:
            self.mode_box.addItem("RTSP (live video)", "rtsp")
        self.mode_box.addItem("Snapshot (JPEG poll)", "snapshot")
        self.mode_box.currentIndexChanged.connect(self.restart_active_streams)
        bar.addWidget(self.mode_box)

        if not HAS_CV2:
            hint = QLabel("Install opencv-python for RTSP video")
            hint.setStyleSheet("color: #e6b85c; font-size: 11px;")
            bar.addWidget(hint)

        bar.addStretch(1)

        info = QLabel(QT_BINDING)
        info.setStyleSheet("color: #777; font-size: 11px;")
        bar.addWidget(info)

        root.addLayout(bar)

        # Camera grid
        self.grid_widget = QWidget()
        self.grid = QGridLayout(self.grid_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        root.addWidget(self.grid_widget, stretch=1)

        self.tiles = []
        for idx, cam in enumerate(CAMERAS):
            tile = CameraTile(idx, cam, self.grid_widget)
            tile.double_clicked.connect(self.toggle_zoom)
            self.tiles.append(tile)

        self.set_layout_count(4)

    @property
    def _substream(self) -> bool:
        return bool(self.stream_box.currentData())

    @property
    def _mode(self) -> str:
        return str(self.mode_box.currentData())

    def set_layout_count(self, count: int):
        self._layout_count = count
        self.layout_buttons[count].setChecked(True)

        # Clear grid placement without deleting tiles
        for tile in self.tiles:
            self.grid.removeWidget(tile)
            tile.hide()

        # Reset stretch factors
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

        for idx, tile in enumerate(self.tiles):
            if idx < count:
                r, c = positions[idx]
                self.grid.addWidget(tile, r, c)
                tile.show()
                tile.start_stream(self._substream, self._mode)
            else:
                tile.stop_stream()

    def restart_active_streams(self):
        for idx, tile in enumerate(self.tiles):
            if idx < self._layout_count:
                tile.start_stream(self._substream, self._mode)

    def toggle_zoom(self, slot_index: int):
        if self._layout_count > 1:
            self._prev_layout_count = self._layout_count
            self._prev_slot0_cam = self.tiles[0].current_cam
            target_cam = self.tiles[slot_index].current_cam
            self.tiles[0].set_cam(target_cam, restart=False)
            self.set_layout_count(1)
        else:
            self.tiles[0].set_cam(self._prev_slot0_cam, restart=False)
            self.set_layout_count(self._prev_layout_count)

    def closeEvent(self, event):
        for tile in self.tiles:
            tile.stop_stream()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
