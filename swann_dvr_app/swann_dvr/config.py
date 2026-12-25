"""Persistent application configuration and FFmpeg discovery."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List


DEFAULT_CAMERAS = [1, 2, 3, 4]


def get_config_dir() -> Path:
    """Return a cross-platform per-user configuration directory."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "SwannDvrStudio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SwannDvrStudio"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "swann-dvr-studio"


def get_config_path() -> Path:
    return get_config_dir() / "config.json"


def find_ffmpeg(preferred: str = "") -> str:
    """Locate an ffmpeg binary from preferred path, PATH, or repo root."""
    if preferred and os.path.isfile(preferred):
        return preferred

    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path

    # Check alongside this package and in parent repo directory (e.g. C:\code\swann\ffmpeg.exe)
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    pkg_dir = Path(__file__).resolve().parent
    candidates = [
        pkg_dir.parent / exe_name,
        pkg_dir.parent.parent / exe_name,
        Path.cwd() / exe_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


@dataclass
class DvrConfig:
    dvr_ip: str = "192.168.0.228"
    http_port: int = 85
    rtsp_port: int = 554
    username: str = "admin"
    password: str = "12345"
    cameras: List[int] = field(default_factory=lambda: list(DEFAULT_CAMERAS))
    export_dir: str = ""
    ffmpeg_path: str = ""
    snapshot_interval_ms: int = 250
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    web_stream: str = "sub"
    web_fps: int = 10
    web_quality: int = 5
    web_stall_timeout: float = 8.0

    def __post_init__(self) -> None:
        if not self.cameras:
            self.cameras = list(DEFAULT_CAMERAS)
        if not self.export_dir:
            self.export_dir = str(Path.cwd() / "dvr_exports")

    @property
    def base_url(self) -> str:
        return f"http://{self.dvr_ip}:{self.http_port}"

    def resolved_ffmpeg(self) -> str:
        return find_ffmpeg(self.ffmpeg_path)

    def save(self, path: Path | None = None) -> Path:
        target = path or get_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(asdict(self), fh, indent=2)
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "DvrConfig":
        target = path or get_config_path()
        if not target.is_file():
            return cls()
        try:
            with open(target, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            return cls(**filtered)
        except Exception:
            return cls()
