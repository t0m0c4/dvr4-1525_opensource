"""
Simple HTTP server showing a live 4-camera grid from a Swann DVR4-1525.

Uses one ffmpeg process per camera (RTSP over TCP -> MJPEG) and fans frames out
to any number of browser clients, so the DVR only serves 1 RTSP stream per camera.
A built-in watchdog detects exited or stalled streams and restarts them automatically.

Requirements:
  - Python 3 (standard library only, no pip packages required)
  - ffmpeg available on PATH (or pass --ffmpeg /path/to/ffmpeg)

Usage:
  python dvr_web_server.py
  python dvr_web_server.py --port 8080 --stream sub --fps 10 --stall-timeout 8
"""

import argparse
import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlparse

# --- CONFIGURE THESE ---
DVR_IP = "192.168.0.228"
RTSP_PORT = 554
USERNAME = "admin"
PASSWORD = "12345"
CAMERAS = [1, 2, 3, 4]
# -----------------------

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"
MAX_BUFFER_BYTES = 2 * 1024 * 1024


def channel_id(cam: int, substream: bool) -> int:
    return cam * 100 + (2 if substream else 1)


def rtsp_url(dvr_ip: str, rtsp_port: int, username: str, password: str, ch: int) -> str:
    user = quote(username, safe="")
    pwd = quote(password, safe="")
    return f"rtsp://{user}:{pwd}@{dvr_ip}:{rtsp_port}/PSIA/Streaming/channels/{ch}"


class CameraWorker:
    """Manages one ffmpeg RTSP->MJPEG subprocess with stall detection and auto-restart."""

    def __init__(self, cam: int, url: str, ffmpeg_bin: str, fps: int, quality: int,
                 stall_timeout: float, start_delay: float = 0.0):
        self.cam = cam
        self.url = url
        self.ffmpeg_bin = ffmpeg_bin
        self.fps = fps
        self.quality = quality
        self.stall_timeout = stall_timeout
        self.start_delay = start_delay

        self._stop_event = threading.Event()
        self._cond = threading.Condition()
        self._proc = None
        self._proc_lock = threading.Lock()

        self._latest_frame = None
        self._frame_seq = 0
        self._frame_times = collections.deque(maxlen=30)
        self._last_frame_mono = 0.0
        self._start_mono = 0.0
        self._restart_count = 0
        self._state = "starting"
        self._last_error = ""
        self._force_restart = False
        self._clients = 0

        self._runner = threading.Thread(target=self._run_loop, name=f"cam-{cam}", daemon=True)
        self._watchdog = threading.Thread(target=self._watchdog_loop, name=f"wd-{cam}", daemon=True)

    def start(self):
        self._runner.start()
        self._watchdog.start()

    def stop(self):
        self._stop_event.set()
        self._kill_proc()
        with self._cond:
            self._cond.notify_all()

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def request_restart(self, reason: str = "Manual restart"):
        with self._cond:
            self._force_restart = True
            self._last_error = reason
            self._state = "restarting"
        self._kill_proc()

    def status(self) -> dict:
        now = time.monotonic()
        with self._cond:
            fps = 0.0
            if len(self._frame_times) >= 2:
                span = self._frame_times[-1] - self._frame_times[0]
                if span > 0:
                    fps = (len(self._frame_times) - 1) / span
            age = (now - self._last_frame_mono) if self._last_frame_mono > 0 else None
            return {
                "cam": self.cam,
                "state": self._state,
                "fps": round(fps, 1),
                "frame_age_sec": round(age, 1) if age is not None else None,
                "restarts": self._restart_count,
                "clients": self._clients,
                "last_error": self._last_error,
                "has_frame": self._latest_frame is not None,
            }

    def get_latest_frame(self):
        with self._cond:
            return self._latest_frame

    def add_client(self):
        with self._cond:
            self._clients += 1

    def remove_client(self):
        with self._cond:
            self._clients = max(0, self._clients - 1)

    def wait_for_frame(self, last_seq: int, timeout: float = 2.0):
        with self._cond:
            if self._frame_seq == last_seq and not self._stop_event.is_set():
                self._cond.wait(timeout=timeout)
            return self._frame_seq, self._latest_frame

    def _kill_proc(self):
        with self._proc_lock:
            proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except OSError:
            pass

    def _build_cmd(self):
        return [
            self.ffmpeg_bin,
            "-hide_banner",
            "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-fflags", "nobuffer",
            "-flags", "low_delay",
            "-analyzeduration", "1000000",
            "-probesize", "500000",
            "-i", self.url,
            "-an",
            "-r", str(self.fps),
            "-q:v", str(self.quality),
            "-f", "mjpeg",
            "pipe:1",
        ]

    def _drain_stderr(self, proc, tail_lines):
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    tail_lines.append(line)
        except Exception:
            pass

    def _watchdog_loop(self):
        while not self._stop_event.is_set():
            self._stop_event.wait(1.0)
            if self._stop_event.is_set():
                break

            with self._proc_lock:
                proc = self._proc
            if proc is None or proc.poll() is not None:
                continue

            now = time.monotonic()
            with self._cond:
                last = self._last_frame_mono
                started = self._start_mono
                ref_time = max(last, started)
                stalled_for = now - ref_time
                # Allow a bit longer on initial startup before first frame
                limit = self.stall_timeout if last > 0 else max(self.stall_timeout, 12.0)
                if stalled_for > limit and not self._force_restart:
                    self._state = "stalled"
                    self._last_error = f"No frame for {stalled_for:.1f}s — restarting"
                    print(f"[Cam {self.cam}] Watchdog: no frame for {stalled_for:.1f}s, killing ffmpeg", flush=True)
                    should_kill = True
                else:
                    should_kill = False

            if should_kill:
                self._kill_proc()

    def _run_loop(self):
        if self.start_delay > 0:
            self._stop_event.wait(self.start_delay)

        attempt = 0
        while not self._stop_event.is_set():
            attempt += 1
            now = time.monotonic()
            with self._cond:
                self._force_restart = False
                self._start_mono = now
                self._last_frame_mono = 0.0
                self._frame_times.clear()
                self._state = "starting" if attempt == 1 else "restarting"

            stderr_tail = collections.deque(maxlen=6)
            cmd = self._build_cmd()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                )
            except OSError as exc:
                with self._cond:
                    self._state = "error"
                    self._last_error = f"Failed to launch ffmpeg: {exc}"
                print(f"[Cam {self.cam}] Failed to launch ffmpeg: {exc}", flush=True)
                self._stop_event.wait(3.0)
                continue

            with self._proc_lock:
                self._proc = proc

            stderr_thread = threading.Thread(
                target=self._drain_stderr, args=(proc, stderr_tail), daemon=True
            )
            stderr_thread.start()

            buf = bytearray()
            got_frame = False
            try:
                while not self._stop_event.is_set():
                    chunk = proc.stdout.read(16384)
                    if not chunk:
                        break
                    buf.extend(chunk)

                    while True:
                        start = buf.find(SOI)
                        if start == -1:
                            if len(buf) > 1:
                                del buf[:-1]
                            break
                        if start > 0:
                            del buf[:start]
                        end = buf.find(EOI, 2)
                        if end == -1:
                            if len(buf) > MAX_BUFFER_BYTES:
                                buf.clear()
                            break
                        frame = bytes(buf[:end + 2])
                        del buf[:end + 2]

                        t = time.monotonic()
                        got_frame = True
                        with self._cond:
                            self._latest_frame = frame
                            self._frame_seq += 1
                            self._last_frame_mono = t
                            self._frame_times.append(t)
                            self._state = "live"
                            self._last_error = ""
                            self._cond.notify_all()
            finally:
                self._kill_proc()
                try:
                    proc.wait(timeout=1.5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                stderr_thread.join(timeout=1.0)
                with self._proc_lock:
                    self._proc = None

            if self._stop_event.is_set():
                break

            err_msg = stderr_tail[-1] if stderr_tail else "ffmpeg exited"
            with self._cond:
                self._restart_count += 1
                if self._state not in ("stalled", "restarting") or not self._last_error:
                    self._last_error = err_msg
                self._state = "restarting"
                print(
                    f"[Cam {self.cam}] Restarting (#{self._restart_count}): {self._last_error}",
                    flush=True,
                )

            delay = 1.5 if got_frame else min(1.5 + attempt * 0.5, 5.0)
            self._stop_event.wait(delay)


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Swann DVR Live View</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; background: #111; color: #eee; font-family: system-ui, -apple-system, sans-serif; }
  body { display: flex; flex-direction: column; }
  header {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    padding: 8px 12px; background: #1c1c1c; border-bottom: 1px solid #333;
  }
  header h1 { font-size: 15px; font-weight: 600; margin-right: 8px; }
  button {
    background: #2d2d2d; color: #eee; border: 1px solid #444;
    padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 12px;
  }
  button:hover { background: #3a3a3a; }
  button.active { background: #2563eb; border-color: #3b82f6; }
  .hint { margin-left: auto; color: #888; font-size: 12px; }
  main {
    flex: 1; display: grid; gap: 6px; padding: 6px; min-height: 0;
    grid-template-columns: 1fr 1fr; grid-template-rows: 1fr 1fr;
  }
  main.layout-1 { grid-template-columns: 1fr; grid-template-rows: 1fr; }
  main.layout-2 { grid-template-columns: 1fr 1fr; grid-template-rows: 1fr; }
  .tile {
    display: flex; flex-direction: column; min-height: 0; min-width: 0;
    background: #0a0a0a; border: 1px solid #2b2b2b; border-radius: 4px; overflow: hidden;
  }
  .tile.hidden { display: none; }
  .tile-bar {
    display: flex; align-items: center; gap: 8px; padding: 4px 8px;
    background: #1f1f1f; font-size: 12px; border-bottom: 1px solid #2b2b2b;
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #666; flex-shrink: 0; }
  .dot.live { background: #22c55e; }
  .dot.starting, .dot.restarting { background: #f59e0b; }
  .dot.stalled, .dot.error { background: #ef4444; }
  .cam-title { font-weight: 600; }
  .cam-meta { color: #aaa; font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .tile-bar button { margin-left: auto; padding: 2px 7px; font-size: 11px; }
  .video-wrap { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; background: #000; }
  .video-wrap img { width: 100%; height: 100%; object-fit: contain; display: block; cursor: pointer; }
</style>
</head>
<body>
<header>
  <h1>Swann DVR Live</h1>
  <button id="btn-4" class="active" onclick="setLayout(4)">4 Cams</button>
  <button id="btn-2" onclick="setLayout(2)">2 Cams</button>
  <button id="btn-1" onclick="setLayout(1)">1 Cam</button>
  <button onclick="restartAll()">Restart All</button>
  <span class="hint">Double-click a camera to zoom</span>
</header>
<main id="grid" class="layout-4"></main>
<script>
const CAMS = __CAMS_JSON__;
let layoutCount = 4;
let prevLayout = 4;
let zoomedCam = null;

const grid = document.getElementById("grid");

for (const cam of CAMS) {
  const tile = document.createElement("div");
  tile.className = "tile";
  tile.id = "tile-" + cam;
  tile.innerHTML = `
    <div class="tile-bar">
      <span class="dot starting" id="dot-${cam}"></span>
      <span class="cam-title">Camera ${cam}</span>
      <span class="cam-meta" id="meta-${cam}">connecting...</span>
      <button onclick="restartCam(${cam})">Restart</button>
    </div>
    <div class="video-wrap">
      <img id="img-${cam}" src="/stream/${cam}" alt="Camera ${cam}" title="Double-click to zoom">
    </div>`;
  const img = tile.querySelector("img");
  img.addEventListener("dblclick", () => toggleZoom(cam));
  img.addEventListener("error", () => {
    setTimeout(() => { img.src = "/stream/" + cam + "?t=" + Date.now(); }, 1500);
  });
  grid.appendChild(tile);
}

function setLayout(count) {
  layoutCount = count;
  zoomedCam = null;
  grid.className = "layout-" + count;
  for (const n of [1, 2, 4]) {
    document.getElementById("btn-" + n).classList.toggle("active", n === count);
  }
  CAMS.forEach((cam, idx) => {
    document.getElementById("tile-" + cam).classList.toggle("hidden", idx >= count);
  });
}

function toggleZoom(cam) {
  if (zoomedCam === null && layoutCount > 1) {
    prevLayout = layoutCount;
    zoomedCam = cam;
    grid.className = "layout-1";
    for (const c of CAMS) {
      document.getElementById("tile-" + c).classList.toggle("hidden", c !== cam);
    }
    for (const n of [1, 2, 4]) {
      document.getElementById("btn-" + n).classList.toggle("active", n === 1);
    }
  } else {
    setLayout(prevLayout);
  }
}

async function restartCam(cam) {
  await fetch("/api/restart/" + cam, { method: "POST" });
  const img = document.getElementById("img-" + cam);
  setTimeout(() => { img.src = "/stream/" + cam + "?t=" + Date.now(); }, 400);
}

async function restartAll() {
  await fetch("/api/restart/all", { method: "POST" });
  for (const cam of CAMS) {
    const img = document.getElementById("img-" + cam);
    setTimeout(() => { img.src = "/stream/" + cam + "?t=" + Date.now(); }, 400);
  }
}

async function pollStatus() {
  try {
    const res = await fetch("/api/status", { cache: "no-store" });
    const data = await res.json();
    for (const s of data.cameras) {
      const dot = document.getElementById("dot-" + s.cam);
      const meta = document.getElementById("meta-" + s.cam);
      if (!dot || !meta) continue;
      dot.className = "dot " + s.state;
      let text = s.state.toUpperCase();
      if (s.state === "live") {
        text += ` • ${s.fps.toFixed(1)} fps`;
        if (s.frame_age_sec !== null && s.frame_age_sec > 2) {
          text += ` • age ${s.frame_age_sec.toFixed(1)}s`;
        }
      } else if (s.last_error) {
        text += ` • ${s.last_error}`;
      }
      if (s.restarts > 0) {
        text += ` • restarts: ${s.restarts}`;
      }
      meta.textContent = text;
    }
  } catch (e) {
    // ignore transient poll failures
  }
}

pollStatus();
setInterval(pollStatus, 2000);
</script>
</body>
</html>
"""


def make_handler(workers: dict):
    index_bytes = INDEX_HTML.replace("__CAMS_JSON__", json.dumps(list(workers.keys()))).encode("utf-8")

    class DvrRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            # Keep logs quiet for routine snapshot/status requests
            if "/api/status" not in (self.path or ""):
                super().log_message(format, *args)

        def _send_json(self, payload: dict, status: int = 200):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlparse(self.path).path

            if path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(index_bytes)))
                self.end_headers()
                self.wfile.write(index_bytes)
                return

            if path == "/api/status":
                cams = [w.status() for w in workers.values()]
                self._send_json({"cameras": cams})
                return

            if path.startswith("/snapshot/"):
                cam = self._parse_cam(path.removeprefix("/snapshot/"))
                worker = workers.get(cam)
                if worker is None:
                    self.send_error(404, "Unknown camera")
                    return
                frame = worker.get_latest_frame()
                if frame is None:
                    self.send_error(503, "No frame available yet")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(frame)))
                self.end_headers()
                self.wfile.write(frame)
                return

            if path.startswith("/stream/"):
                cam = self._parse_cam(path.removeprefix("/stream/"))
                worker = workers.get(cam)
                if worker is None:
                    self.send_error(404, "Unknown camera")
                    return
                self._serve_mjpeg(worker)
                return

            self.send_error(404, "Not found")

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/api/restart/all":
                for w in workers.values():
                    w.request_restart("Manual restart")
                self._send_json({"ok": True})
                return

            if path.startswith("/api/restart/"):
                cam = self._parse_cam(path.removeprefix("/api/restart/"))
                worker = workers.get(cam)
                if worker is None:
                    self.send_error(404, "Unknown camera")
                    return
                worker.request_restart("Manual restart")
                self._send_json({"ok": True, "cam": cam})
                return

            self.send_error(404, "Not found")

        def _parse_cam(self, text: str):
            try:
                return int(text.strip().rstrip("/"))
            except ValueError:
                return None

        def _serve_mjpeg(self, worker: CameraWorker):
            boundary = b"frame"
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            worker.add_client()
            last_seq = -1
            try:
                while not worker.is_stopped():
                    seq, frame = worker.wait_for_frame(last_seq, timeout=2.0)
                    if worker.is_stopped():
                        break
                    if frame is None or seq == last_seq:
                        continue
                    last_seq = seq
                    header = (
                        b"--" + boundary + b"\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n"
                    )
                    self.wfile.write(header)
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                worker.remove_client()

    return DvrRequestHandler


def parse_args():
    parser = argparse.ArgumentParser(
        description="HTTP live 4-camera server for Swann DVR4-1525 with stuck-stream watchdog."
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    parser.add_argument("--dvr-ip", default=DVR_IP, help=f"DVR IP (default: {DVR_IP})")
    parser.add_argument("--rtsp-port", type=int, default=RTSP_PORT, help=f"RTSP port (default: {RTSP_PORT})")
    parser.add_argument("--user", default=USERNAME, help="DVR username")
    parser.add_argument("--password", default=PASSWORD, help="DVR password")
    parser.add_argument(
        "--stream", choices=("sub", "main"), default="sub",
        help="DVR stream quality: 'sub' (352x240, default) or 'main' (704x480)",
    )
    parser.add_argument("--fps", type=int, default=10, help="Output MJPEG frame rate per camera (default: 10)")
    parser.add_argument("--quality", type=int, default=5, help="JPEG quality 2 (best) - 31 (smallest), default: 5")
    parser.add_argument(
        "--stall-timeout", type=float, default=8.0,
        help="Seconds without a new frame before restarting a camera stream (default: 8.0)",
    )
    parser.add_argument("--ffmpeg", default=None, help="Path to ffmpeg executable (default: find on PATH)")
    return parser.parse_args()


def main():
    args = parse_args()
    ffmpeg_bin = args.ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg_bin:
        print("Error: ffmpeg not found on PATH. Install ffmpeg or pass --ffmpeg /path/to/ffmpeg.")
        sys.exit(1)

    substream = args.stream == "sub"
    workers = {}
    for idx, cam in enumerate(CAMERAS):
        ch = channel_id(cam, substream)
        url = rtsp_url(args.dvr_ip, args.rtsp_port, args.user, args.password, ch)
        worker = CameraWorker(
            cam=cam,
            url=url,
            ffmpeg_bin=ffmpeg_bin,
            fps=max(1, args.fps),
            quality=max(2, min(31, args.quality)),
            stall_timeout=max(3.0, args.stall_timeout),
            start_delay=idx * 0.2,
        )
        workers[cam] = worker
        worker.start()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(workers))
    server.daemon_threads = True

    def shutdown(_signum=None, _frame=None):
        print("\nShutting down...", flush=True)
        for w in workers.values():
            w.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, shutdown)

    print(f"Swann DVR HTTP viewer running on http://localhost:{args.port} (bind {args.host}:{args.port})")
    print(f"Stream: {args.stream} | FPS: {args.fps} | Stall timeout: {args.stall_timeout}s | ffmpeg: {ffmpeg_bin}")
    print("Press Ctrl+C to stop.", flush=True)

    try:
        server.serve_forever()
    finally:
        for w in workers.values():
            w.stop()
        server.server_close()


if __name__ == "__main__":
    main()
