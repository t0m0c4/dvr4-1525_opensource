# Swann DVR4-1525 Open-Source Tools

Unofficial desktop and CLI utilities for viewing, configuring, and exporting footage from a **Swann DVR4-1525** (Hikvision OEM, `DVRDVS-Webs`, firmware `V2.2.12`) over its legacy **PSIA** HTTP API and **RTSP** streams.

> **Note:** Before using or publishing a fork, update the DVR IP address, port, username, and password constants at the top of the source files you use.

## Contents

| Path | Description |
| --- | --- |
| `qt_viewer/` | Native C++ Qt 6 live camera viewer (**1, 2, or 4** camera layouts, double-click to zoom, RTSP over TCP with stall watchdog & auto-reconnect, HTTP JPEG snapshot fallback). |
| `qt_alarms/` | Native C++ Qt 6 configuration app for **Motion Detection** (interactive 15×22 grid over live snapshot), **Alarm Actions**, **Arming Schedules**, **System Alarms**, and **Storage / Disk** fullness & format. |
| `dvr_web_server.py` | Python 3 HTTP server showing a live 4-camera grid in any browser (`ffmpeg` RTSP → MJPEG fan-out with automatic stuck-stream detection & restart). |
| `dvr_export.py` | CLI tool to search and download recordings by channel, date, and time window (saves raw MPEG-PS `.mpg` files). |
| `dvr_set_time.py` | CLI tool to inspect or update DVR time, timezone (POSIX-inverted PSIA format), and optional US DST rule while keeping NTP enabled. |
| `dvr_viewer.py` | Lightweight Python Qt (`PySide6`/`PyQt6`) viewer prototype with optional `opencv-python` RTSP or HTTP snapshot polling. |

## Verified DVR4-1525 Endpoints

| Feature | Endpoint |
| --- | --- |
| Device info | `GET /PSIA/System/deviceInfo` |
| Time & timezone | `GET`/`PUT /PSIA/System/time` |
| Recording search | `POST /PSIA/ContentMgmt/search` (max 64 results/page, paginated) |
| Recording download | `POST /PSIA/Custom/SelfExt/ContentMgmt/download` (MPEG-PS `Opaque/data`) |
| Motion detection | `GET`/`PUT /PSIA/Custom/SelfExt/MotionDetection/{1..4}` |
| Alarm triggers | `GET`/`PUT /PSIA/Custom/SelfExt/Event/triggers/{id}` |
| Arming schedules | `GET`/`PUT /PSIA/Custom/SelfExt/Event/schedules/VMD_video{1..4}` |
| Disk status / format | `GET /PSIA/Custom/SelfExt/ContentMgmt/Storage/hdd`, `PUT .../hdd/{id}/format`, `GET .../hdd/{id}/formatStatus` |
| JPEG snapshot | `GET /PSIA/Streaming/channels/{ch}/picture` (Digest Auth) |
| RTSP live video | `rtsp://USER:PASS@DVR_IP:554/PSIA/Streaming/channels/{ch}` (`101`–`401` main, `102`–`402` sub) |

---

## Configuration

Update the constants at the top of each app/script before building or running:

- **C++ apps:** `kDvrIp`, `kHttpPort`, `kRtspPort`, `kUsername`, `kPassword` in:
  - `qt_viewer/DvrViewer.cpp`
  - `qt_alarms/DvrAlarms.cpp`
- **Python scripts:** `DVR_IP`, `DVR_PORT`, `RTSP_PORT`, `USERNAME`, `PASSWORD` at the top of each `.py` file.

---

## Building the Qt 6 Apps

### Windows (Qt 6 + MinGW + CMake + Ninja)

Adjust paths if your Qt version differs (example uses `C:\Qt\6.12.1\mingw_64`):

```powershell
$env:PATH = "C:\Qt\Tools\mingw1510_64\bin;C:\Qt\Tools\Ninja;C:\Qt\Tools\CMake_64\bin;$env:PATH"

# Live Viewer
cmake -S qt_viewer -B qt_viewer/build -G Ninja -DCMAKE_PREFIX_PATH=C:/Qt/6.12.1/mingw_64 -DCMAKE_BUILD_TYPE=Release
cmake --build qt_viewer/build

# Motion / Alarms / Storage
cmake -S qt_alarms -B qt_alarms/build -G Ninja -DCMAKE_PREFIX_PATH=C:/Qt/6.12.1/mingw_64 -DCMAKE_BUILD_TYPE=Release
cmake --build qt_alarms/build
```

Optional — bundle Qt/FFmpeg/MinGW DLLs next to each `.exe` so they run standalone:

```powershell
$env:PATH = "C:\Qt\6.12.1\mingw_64\bin;C:\Qt\Tools\mingw1510_64\bin;$env:PATH"
windeployqt.exe --release --compiler-runtime qt_viewer/build/SwannDvrViewer.exe
windeployqt.exe --release --compiler-runtime qt_alarms/build/SwannDvrAlarms.exe
```

### Linux

Install dependencies:

- **Ubuntu 24.04+ / Debian:**
  ```bash
  sudo apt update
  sudo apt install build-essential cmake ninja-build qt6-base-dev qt6-multimedia-dev ffmpeg
  ```
- **Fedora:**
  ```bash
  sudo dnf install gcc-c++ cmake ninja-build qt6-qtbase-devel qt6-qtmultimedia-devel ffmpeg
  ```
- **Arch:**
  ```bash
  sudo pacman -S base-devel cmake ninja qt6-base qt6-multimedia ffmpeg
  ```

Build & run:

```bash
cmake -S qt_viewer -B qt_viewer/build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build qt_viewer/build

cmake -S qt_alarms -B qt_alarms/build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build qt_alarms/build

./qt_viewer/build/SwannDvrViewer
./qt_alarms/build/SwannDvrAlarms
```

> **Note:** `SwannDvrViewer` uses Qt 6's FFmpeg media backend (`QT_MEDIA_BACKEND=ffmpeg` and `QT_FFMPEG_RTSP_TRANSPORT=tcp`), which requires Qt 6.4+ (Qt 6.10+ for `QT_FFMPEG_RTSP_TRANSPORT`). If you installed Qt via the Qt Online Installer (e.g. `~/Qt/6.12.1/gcc_64`), pass `-DCMAKE_PREFIX_PATH=~/Qt/6.12.1/gcc_64` to CMake.

---

## Python Tools

### Export recordings (`dvr_export.py`)

```bash
pip install requests
python3 dvr_export.py -c 1 -d 2026-12-21
python3 dvr_export.py -c all --start 14:00 --end 16:30 --all
```

Recordings are saved as `.mpg` (MPEG-2 Program Stream). To remux to `.mp4` without re-encoding:

```bash
ffmpeg -i input.mpg -c copy output.mp4
```

### Sync DVR time & timezone (`dvr_set_time.py`)

```bash
pip install requests
python3 dvr_set_time.py --show       # read current DVR clock
python3 dvr_set_time.py --dry-run    # preview XML payload
python3 dvr_set_time.py              # keep NTP enabled, set PC timezone offset
python3 dvr_set_time.py --dst        # also append US DST rule
```

### Live 4-camera HTTP server (`dvr_web_server.py`)

Requires Python 3 (stdlib only) and `ffmpeg` on `PATH` (or `--ffmpeg /path/to/ffmpeg`):

```bash
python3 dvr_web_server.py --port 8080 --stream sub --fps 10 --stall-timeout 8
```

Open `http://localhost:8080` in a browser.

### Python Qt viewer prototype (`dvr_viewer.py`)

```bash
pip install PySide6 requests opencv-python   # omit opencv-python for snapshot-only mode
python3 dvr_viewer.py
```

---

## Preview a Stream Directly with `ffplay`

```bash
ffplay -rtsp_transport tcp -fflags nobuffer -flags low_delay -framedrop \
  "rtsp://admin:YOUR_PASSWORD@192.168.0.228:554/PSIA/Streaming/channels/101"
```

---

## License

MIT (or update with your preferred license).
