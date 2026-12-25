"""Application entrypoint for Swann DVR Studio."""

from __future__ import annotations

import argparse
import ctypes
import glob
import os
import sys
from pathlib import Path


def _preload_pyside_ffmpeg_dlls() -> None:
    """
    Work around a PySide6-on-Windows issue where QPluginLoader fails to load
    plugins/multimedia/ffmpegmediaplugin.dll because its sibling av*.dll / sw*.dll
    libraries live in the PySide6 package root rather than on PATH.
    Preloading them into the process ensures Qt selects the FFmpeg backend
    instead of silently falling back to Windows Media Foundation (which cannot play RTSP).
    """
    if sys.platform != "win32":
        return
    try:
        import PySide6

        base = os.path.dirname(PySide6.__file__)
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(base)
        os.environ["PATH"] = base + os.pathsep + os.environ.get("PATH", "")
        for pattern in (
            "avutil-*.dll",
            "swresample-*.dll",
            "swscale-*.dll",
            "avcodec-*.dll",
            "avformat-*.dll",
        ):
            for dll_path in glob.glob(os.path.join(base, pattern)):
                try:
                    ctypes.WinDLL(dll_path)
                except OSError:
                    pass
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Swann DVR Studio — unified cross-platform Qt 6 desktop app for Swann DVR4-1525."
    )
    parser.add_argument(
        "--no-autoplay",
        action="store_true",
        help="Start without automatically opening live RTSP streams.",
    )
    args, qt_args = parser.parse_known_args(argv)

    # Prefer Qt's FFmpeg media backend and force RTSP over TCP before QApplication init
    os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
    os.environ.setdefault("QT_FFMPEG_RTSP_TRANSPORT", "tcp")
    _preload_pyside_ffmpeg_dlls()

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .config import DvrConfig
    from .ui.main_window import MainWindow
    from .ui.theme import APP_STYLESHEET

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("Swann DVR Studio")
    app.setOrganizationName("SwannDvrTools")
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)

    icon_path = Path(__file__).resolve().parent / "assets" / "app.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    config = DvrConfig.load()
    window = MainWindow(config, auto_start_live=not args.no_autoplay)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
