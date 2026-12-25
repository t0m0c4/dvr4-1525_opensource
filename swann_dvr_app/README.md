# Swann DVR Studio

Unified, native cross-platform **Python + Qt 6 (`PySide6`)** desktop application for managing and viewing a **Swann DVR4-1525** (Hikvision OEM / PSIA HTTP API + RTSP).

This single app replaces all separate C++ programs and CLI scripts from the parent repository:

| Tab / Feature | Replaces | What it does |
| --- | --- | --- |
| **Live View** | `qt_viewer/`, `dvr_viewer.py` | 1 / 2 / 4 camera grid, double-click zoom, Sub (`352×240`) & Main (`704×480`) streams, 3 engines (**Qt FFmpeg RTSP**, **FFmpeg Pipe RTSP**, **HTTP Snapshot Poll**), stall watchdog + auto-reconnect, per-camera snapshot save, auto-pause off-tab. |
| **Motion & Schedules** | `qt_alarms/` (Motion tab) | Interactive 15×22 motion zone grid over live camera snapshot, sensitivity slider, alarm actions (buzzer, monitor, email, FTP, center, record channels), and 7-day arming schedule (`All 24/7`, `Copy Mon → All`), preserving IO & holiday blocks. |
| **System Alarms** | `qt_alarms/` (System Alarms) | Configure Beep, Monitor Alarm, Email, Notify Center, and FTP for all 8 DVR system exception events. |
| **Storage / Disk** | `qt_alarms/` (Storage tab) | Inspect HDD capacity, free space, color-coded fullness bars, and format drives with typed `FORMAT` confirmation + live progress polling. |
| **Recordings / Export** | `dvr_export.py` | Paginated recording search by channel (`1–4` or `All`), local date, and time window; batch download `.mpg` clips with live progress & cancel; optional lossless `ffmpeg -c copy` remux to `.mp4`. |
| **Time & NTP** | `dvr_set_time.py` | Inspect DVR clock vs PC local time and NTP servers, auto-generate PSIA POSIX-inverted timezone strings (with optional US DST rule), switch NTP/Manual mode, preview XML payload, and apply. |
| **Web Server** | `dvr_web_server.py` | Start/stop the embedded HTTP MJPEG 4-camera browser server (`ffmpeg` RTSP-over-TCP fan-out with watchdog & auto-restart), monitor per-camera FPS/restarts/clients, and open directly in a browser. |
| **Connection Settings** | Hardcoded constants | Centralized DVR IP, HTTP/RTSP ports, credentials, FFmpeg binary path, and default export folder saved in your OS user config directory, plus **Test Connection** & **Device Info**. |

## Quick Start

### 1. Create a virtual environment and install dependencies

**Windows (PowerShell):**
```powershell
cd swann_dvr_app
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

**macOS / Linux:**
```bash
cd swann_dvr_app
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 run.py
```

### 2. Configure your DVR

Click **Connection Settings...** in the top-right header bar to set your DVR IP, HTTP port (`85`), RTSP port (`554`), username, and password, then click **Test Connection**. Settings are saved automatically to:
- Windows: `%APPDATA%\SwannDvrStudio\config.json`
- macOS: `~/Library/Application Support/SwannDvrStudio/config.json`
- Linux: `~/.config/swann-dvr-studio/config.json`

### Optional: FFmpeg

`PySide6` bundles Qt's FFmpeg media backend for **Live View (RTSP Qt FFmpeg)** out of the box. For the **Web Server** tab, **FFmpeg Pipe** live mode, or optional **.mp4 remuxing** on export, the app automatically finds `ffmpeg` on your `PATH`, inside `swann_dvr_app/`, or in the parent repo folder (`../ffmpeg.exe`).

## Running Tests

```bash
python -m unittest discover -s tests -v
```
