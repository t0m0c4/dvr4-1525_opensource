import argparse
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
import requests
from requests.auth import HTTPDigestAuth, HTTPBasicAuth

# --- CONFIGURE THESE ---
DVR_IP = "192.168.0.228"
DVR_PORT = 85
USERNAME = "admin"
PASSWORD = "12345"
# -----------------------

BASE_URL = f"http://{DVR_IP}:{DVR_PORT}"
DEVICE_INFO_PATH = "/PSIA/System/deviceInfo"
TIME_PATH = "/PSIA/System/time"
NTP_SERVERS_PATH = "/PSIA/System/time/ntpServers"

# Standard US DST rule in Hikvision/Swann PSIA POSIX format (2nd Sun Mar -> 1st Sun Nov)
US_DST_RULE = "DST01:00:00,M3.2.0/02:00:00,M11.1.0/02:00:00"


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
    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]


def get_dvr_time(session):
    r = session.get(f"{BASE_URL}{TIME_PATH}", timeout=10)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    _strip_ns(root)
    return {
        "timeMode": root.findtext("timeMode"),
        "localTime": root.findtext("localTime"),
        "timeZone": root.findtext("timeZone"),
        "raw": r.text.strip(),
    }


def get_ntp_servers(session):
    r = session.get(f"{BASE_URL}{NTP_SERVERS_PATH}", timeout=10)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    _strip_ns(root)
    servers = []
    for srv in root.findall(".//NTPServer"):
        host = srv.findtext("hostName") or srv.findtext("ipAddress")
        port = srv.findtext("portNo")
        interval = srv.findtext(".//synchronizeInterval")
        if host:
            servers.append({"host": host, "port": port, "interval": interval})
    return servers


def build_posix_tz(local_now: datetime, enable_dst: bool = False) -> str:
    """
    Build a Hikvision/Swann PSIA timezone string matching the PC's local offset.
    PSIA uses POSIX-inverted signs, e.g. UTC-5 (EST) -> 'CST+5:00:00', UTC+0 -> 'CST+0:00:00'.
    """
    utc_offset = local_now.utcoffset() or timedelta(0)
    if enable_dst:
        dst_offset = local_now.dst() or timedelta(0)
        utc_offset = utc_offset - dst_offset

    posix_seconds = -int(utc_offset.total_seconds())
    sign = "+" if posix_seconds >= 0 else "-"
    hours, rem = divmod(abs(posix_seconds), 3600)
    minutes, seconds = divmod(rem, 60)
    tz = f"CST{sign}{hours}:{minutes:02d}:{seconds:02d}"
    if enable_dst:
        tz += US_DST_RULE
    return tz


def build_time_xml(mode: str, tz_str: str, local_dt: datetime = None) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Time version="1.0" xmlns="urn:psialliance-org">',
        f"  <timeMode>{mode}</timeMode>",
    ]
    if mode == "manual":
        dt_str = local_dt.strftime("%Y-%m-%dT%H:%M:%S")
        lines.append(f"  <localTime>{dt_str}</localTime>")
    lines.append(f"  <timeZone>{tz_str}</timeZone>")
    lines.append("</Time>")
    return "\n".join(lines)


def _parse_datetime(value: str) -> datetime:
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(
        f"Invalid datetime {value!r}; expected YYYY-MM-DD HH:MM:SS or YYYY-MM-DDTHH:MM:SS."
    )


def parse_args():
    parser = argparse.ArgumentParser(
        description="View or update date/time/timezone on a Swann DVR4-1525 via PSIA."
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Show current DVR time settings and exit without changing anything.",
    )
    parser.add_argument(
        "--mode",
        choices=("ntp", "manual"),
        default="ntp",
        help="Time mode to set: 'ntp' keeps NTP sync and updates timezone (default); 'manual' sets clock explicitly.",
    )
    parser.add_argument(
        "--tz",
        default=None,
        help="Override PSIA POSIX timezone string (e.g. 'CST+5:00:00'). Defaults to this PC's offset.",
    )
    parser.add_argument(
        "--dst",
        action="store_true",
        help="Append US DST rule (2nd Sunday in March to 1st Sunday in November) to the generated timezone.",
    )
    parser.add_argument(
        "--datetime",
        dest="target_dt",
        type=_parse_datetime,
        default=None,
        help="Explicit local datetime for --mode manual (YYYY-MM-DD HH:MM:SS). Defaults to this PC's current time.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the XML payload that would be sent without modifying the DVR.",
    )
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Skip the confirmation prompt before updating the DVR.",
    )
    return parser.parse_args()


def print_status(info: dict, ntp_servers: list, local_now: datetime, label: str = "Current DVR time"):
    print(f"{label}:")
    print(f"  timeMode : {info.get('timeMode')}")
    print(f"  localTime: {info.get('localTime')}")
    print(f"  timeZone : {info.get('timeZone')}")
    if ntp_servers:
        for srv in ntp_servers:
            print(f"  NTP      : {srv['host']}:{srv['port']} (interval: {srv['interval']} min)")
    print(f"This PC's local time: {local_now.isoformat(timespec='seconds')}")


def main():
    args = parse_args()
    local_now = datetime.now().astimezone()

    try:
        session = get_auth_session()
        current = get_dvr_time(session)
        ntp_servers = get_ntp_servers(session)
    except requests.exceptions.RequestException as e:
        print(f"Error connecting to DVR: {e}")
        sys.exit(1)

    print_status(current, ntp_servers, local_now)
    if args.show:
        return

    tz_str = args.tz or build_posix_tz(local_now, enable_dst=args.dst)
    mode = "NTP" if args.mode == "ntp" else "manual"
    target_dt = None
    if mode == "manual":
        target_dt = args.target_dt or datetime.now()

    xml_payload = build_time_xml(mode, tz_str, local_dt=target_dt)
    print("\nPayload to send via PUT " + f"{BASE_URL}{TIME_PATH}:")
    print(xml_payload)

    if args.dry_run:
        print("\nDry run: no changes sent.")
        return

    if not args.yes:
        reply = input("\nApply these time settings to the DVR? [y/N]: ").strip().lower()
        if reply not in ("y", "yes"):
            print("Cancelled.")
            return

    try:
        r = session.put(
            f"{BASE_URL}{TIME_PATH}",
            data=xml_payload,
            headers={"Content-Type": "application/xml"},
            timeout=10,
        )
        r.raise_for_status()
        root = ET.fromstring(r.content)
        _strip_ns(root)
        status_code = root.findtext("statusCode")
        status_str = root.findtext("statusString")
        print(f"\nDVR response: statusCode={status_code}, statusString={status_str}")
        if status_code not in (None, "1"):
            print(r.text)
            sys.exit(1)

        updated = get_dvr_time(session)
        print()
        print_status(updated, ntp_servers, datetime.now().astimezone(), label="Updated DVR time")
    except requests.exceptions.HTTPError as e:
        print(f"HTTP Error: {e}")
        if e.response is not None and e.response.text:
            print(e.response.text[:500])
        sys.exit(1)
    except requests.exceptions.RequestException as e:
        print(f"Connection Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
