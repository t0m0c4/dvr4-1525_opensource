import argparse
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape as xml_escape
import requests
from requests.auth import HTTPDigestAuth, HTTPBasicAuth

# --- CONFIGURE THESE ---
DVR_IP = "192.168.0.228"
DVR_PORT = 85
USERNAME = "admin"
PASSWORD = "12345"
CHANNEL_ID = 101  # Swann DVR4-1525 recorded tracks: 101, 201, 301, 401
OUTPUT_DIR = "./dvr_exports"
# -----------------------

BASE_URL = f"http://{DVR_IP}:{DVR_PORT}"

# Verified PSIA endpoints for Swann DVR4-1525 (DVRDVS-Webs / firmware V2.2.12)
DEVICE_INFO_PATH = "/PSIA/System/deviceInfo"
SEARCH_PATH = "/PSIA/ContentMgmt/search"
DOWNLOAD_PATH = "/PSIA/Custom/SelfExt/ContentMgmt/download"
MAX_SEARCH_RESULTS = 64  # DVR reports maxSearchMatchResults=64
ALL_CHANNELS = [101, 201, 301, 401]


def get_auth_session():
    """Try Digest Auth first (standard for Hikvision/Swann PSIA), fall back to Basic."""
    session = requests.Session()
    session.auth = HTTPDigestAuth(USERNAME, PASSWORD)
    r = session.get(f"{BASE_URL}{DEVICE_INFO_PATH}", timeout=10)
    if r.status_code == 401:
        session.auth = HTTPBasicAuth(USERNAME, PASSWORD)
        r = session.get(f"{BASE_URL}{DEVICE_INFO_PATH}", timeout=10)
    r.raise_for_status()
    return session


def _strip_ns(root):
    """Strip XML namespaces so ElementTree lookups stay simple."""
    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]


def _extract_size_bytes(playback_uri: str):
    try:
        qs = parse_qs(urlparse(playback_uri).query)
        size_vals = qs.get("size")
        if size_vals:
            return int(size_vals[0])
    except (ValueError, TypeError):
        pass
    return None


def _format_local(iso_dvr: str) -> str:
    """
    Format a timestamp returned by Swann DVR4-1525 PSIA search results.
    Firmware V2.2.12 returns DVR local wall-clock time with a literal 'Z' suffix
    (it does not convert to UTC), so strip the 'Z' and display as-is.
    """
    if not iso_dvr:
        return "unknown"
    cleaned = iso_dvr.strip()
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1]
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_dvr


def search_recordings(session, start_time: str, end_time: str, channel: int):
    """
    Query the DVR for recorded video segments across all pages.
    start_time / end_time format: 'YYYY-MM-DDTHH:MM:SSZ' (DVR local wall-clock time with literal 'Z')
    """
    url = f"{BASE_URL}{SEARCH_PATH}"
    headers = {"Content-Type": "application/xml"}
    results = []
    position = 0

    while True:
        xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<CMSearchDescription>
    <searchID>12345678-1234-1234-1234-123456789012</searchID>
    <trackList>
        <trackID>{channel}</trackID>
    </trackList>
    <timeSpanList>
        <timeSpan>
            <startTime>{start_time}</startTime>
            <endTime>{end_time}</endTime>
        </timeSpan>
    </timeSpanList>
    <maxResults>{MAX_SEARCH_RESULTS}</maxResults>
    <searchResultPostion>{position}</searchResultPostion>
    <metadataList>
        <metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor>
    </metadataList>
</CMSearchDescription>"""

        r = session.post(url, data=xml_payload, headers=headers, timeout=15)
        r.raise_for_status()

        root = ET.fromstring(r.content)
        _strip_ns(root)

        items = root.findall(".//searchMatchItem")
        for item in items:
            playback_uri = item.findtext(".//playbackURI")
            start = item.findtext(".//startTime")
            end = item.findtext(".//endTime")
            if playback_uri:
                results.append({
                    "channel": channel,
                    "uri": playback_uri,
                    "start": start,
                    "end": end,
                    "size": _extract_size_bytes(playback_uri),
                })

        status = (root.findtext(".//responseStatusStrg") or "").upper()
        if status != "MORE" or not items:
            break
        position += len(items)

    return results


def download_recording(session, playback_uri: str, filename: str, output_dir: str = OUTPUT_DIR):
    """Stream the recording directly from the DVR to disk."""
    os.makedirs(output_dir, exist_ok=True)
    filepath = os.path.join(output_dir, filename)

    url = f"{BASE_URL}{DOWNLOAD_PATH}"
    escaped_uri = xml_escape(playback_uri)
    xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<downloadRequest>
    <playbackURI>{escaped_uri}</playbackURI>
</downloadRequest>"""

    headers = {"Content-Type": "application/xml"}
    print(f"Downloading -> {filepath} ...")

    written = 0
    with session.post(url, data=xml_payload, headers=headers, stream=True, timeout=(10, 60)) as r:
        r.raise_for_status()
        expected = r.headers.get("Content-Length")
        with open(filepath, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
                    written += len(chunk)

    if expected and expected.isdigit() and written != int(expected):
        print(f"Warning: saved {written} bytes, expected {expected} bytes: {filepath}")
    else:
        print(f"Saved: {filepath} ({written / (1024 * 1024):.2f} MB)")


def _parse_channels(value: str):
    raw = value.strip().lower()
    if raw == "all":
        return list(ALL_CHANNELS)
    try:
        num = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid channel {value!r}; use 1-4, 101/201/301/401, or 'all'.")
    if 1 <= num <= 4:
        return [num * 100 + 1]
    if num in ALL_CHANNELS:
        return [num]
    raise argparse.ArgumentTypeError(f"Invalid channel {value!r}; use 1-4, 101/201/301/401, or 'all'.")


def _parse_date(value: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid date {value!r}; expected YYYY-MM-DD.")


def _parse_time(value: str):
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(f"Invalid time {value!r}; expected HH:MM or HH:MM:SS.")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Search and download recordings from a Swann DVR4-1525 via PSIA."
    )
    parser.add_argument(
        "-c", "--channel",
        type=_parse_channels,
        default=None,
        help=f"Camera number (1-4), track ID (101, 201, 301, 401), or 'all' (default: {CHANNEL_ID}).",
    )
    parser.add_argument(
        "-d", "--date",
        type=_parse_date,
        default=None,
        help="Local date to search in YYYY-MM-DD format (default: today).",
    )
    parser.add_argument(
        "--start",
        type=_parse_time,
        default=None,
        help="Start of local time window, HH:MM or HH:MM:SS (default: 00:00:00).",
    )
    parser.add_argument(
        "--end",
        type=_parse_time,
        default=None,
        help="End of local time window, HH:MM or HH:MM:SS (default: 23:59:59).",
    )
    parser.add_argument(
        "-o", "--output",
        default=OUTPUT_DIR,
        help=f"Output directory (default: {OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Download all matching clips without prompting.",
    )
    args = parser.parse_args()
    if args.channel is None:
        args.channel = [CHANNEL_ID]
    return args


def _channel_label(track_id: int) -> str:
    return f"Ch {track_id // 100} ({track_id})"


def main():
    args = parse_args()

    local_now = datetime.now()
    target_date = args.date or local_now.date()
    start_clock = args.start or datetime.min.time()
    end_clock = args.end or datetime.max.time().replace(microsecond=0)

    local_start = datetime.combine(target_date, start_clock)
    local_end = datetime.combine(target_date, end_clock)
    if local_start >= local_end:
        print(f"Error: start time ({start_clock}) must be before end time ({end_clock}).")
        sys.exit(1)

    # Swann DVR4-1525 firmware V2.2.12 expects DVR local wall-clock times with a literal 'Z' suffix
    start_time = local_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_time = local_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    channels_desc = ", ".join(_channel_label(ch) for ch in args.channel)
    try:
        session = get_auth_session()
        print(
            f"Searching {BASE_URL} [{channels_desc}] for {target_date} "
            f"{start_clock.strftime('%H:%M:%S')}-{end_clock.strftime('%H:%M:%S')} DVR local..."
        )
        clips = []
        for ch in args.channel:
            clips.extend(search_recordings(session, start_time, end_time, ch))
        clips.sort(key=lambda c: (c["start"] or "", c["channel"]))
    except requests.exceptions.HTTPError as e:
        print(f"HTTP Error: {e}")
        if e.response is not None and e.response.text:
            print(e.response.text[:500])
        sys.exit(1)
    except requests.exceptions.RequestException as e:
        print(f"Connection Error: {e}")
        sys.exit(1)

    if not clips:
        print("No recordings found for that date/channel.")
        return

    print(f"\nFound {len(clips)} recording(s):")
    for idx, c in enumerate(clips):
        size_str = f"  ({c['size'] / (1024 * 1024):.1f} MB)" if c["size"] is not None else ""
        print(
            f"  [{idx}] {_channel_label(c['channel'])}  "
            f"{_format_local(c['start'])}  -->  {_format_local(c['end'])}{size_str}"
        )

    if args.all:
        to_download = clips
    else:
        choice = input("\nEnter clip number to download (or 'all', or 'q' to quit): ").strip().lower()
        if choice == "q":
            return
        if choice == "all":
            to_download = clips
        else:
            try:
                idx = int(choice)
                if not 0 <= idx < len(clips):
                    raise ValueError
                to_download = [clips[idx]]
            except ValueError:
                print(f"Invalid selection: {choice!r}")
                return

    for c in to_download:
        safe_start = (c["start"] or "unknown").replace(":", "-")
        safe_end = (c["end"] or "unknown").replace(":", "-")
        # DVR returns MPEG-2 Program Stream (Opaque/data), not MP4
        filename = f"ch{c['channel']}_{safe_start}_to_{safe_end}.mpg"
        download_recording(session, c["uri"], filename, output_dir=args.output)


if __name__ == "__main__":
    main()