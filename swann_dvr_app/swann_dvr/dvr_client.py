"""Unified PSIA HTTP API client and XML models for Swann DVR4-1525 (Hikvision OEM)."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse
from xml.sax.saxutils import escape as xml_escape

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from .config import DvrConfig

# Verified PSIA endpoints for Swann DVR4-1525 (DVRDVS-Webs / firmware V2.2.12)
DEVICE_INFO_PATH = "/PSIA/System/deviceInfo"
TIME_PATH = "/PSIA/System/time"
NTP_SERVERS_PATH = "/PSIA/System/time/ntpServers"
SEARCH_PATH = "/PSIA/ContentMgmt/search"
DOWNLOAD_PATH = "/PSIA/Custom/SelfExt/ContentMgmt/download"
STORAGE_HDD_PATH = "/PSIA/Custom/SelfExt/ContentMgmt/Storage/hdd"
MAX_SEARCH_RESULTS = 64  # DVR reports maxSearchMatchResults=64

# Standard US DST rule in Hikvision/Swann PSIA POSIX format (2nd Sun Mar -> 1st Sun Nov)
US_DST_RULE = "DST01:00:00,M3.2.0/02:00:00,M11.1.0/02:00:00"

STANDARD_TOGGLE_METHODS = frozenset(
    {"beep", "monitorAlarm", "email", "FTP", "center", "record"}
)

SYSTEM_ALARMS: List[Tuple[str, str]] = [
    ("diskfull", "HDD Full"),
    ("diskerror", "HDD Error"),
    ("nicbroken", "Network Disconnected"),
    ("ipconflict", "IP Conflict"),
    ("illaccess", "Illegal Login"),
    ("badvideo", "Video Exception"),
    ("recordingfailure", "Recording Failure"),
    ("videomismatch", "Video Mismatch"),
]

SYSTEM_ALARM_METHODS: List[Tuple[str, str]] = [
    ("beep", "Audible Beep"),
    ("monitorAlarm", "Monitor Alarm"),
    ("email", "Email"),
    ("center", "Notify Center"),
    ("FTP", "FTP"),
]

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def channel_id(cam: int, substream: bool) -> int:
    return cam * 100 + (2 if substream else 1)


def rtsp_url(config: DvrConfig, ch: int) -> str:
    user = quote(config.username, safe="")
    pwd = quote(config.password, safe="")
    return f"rtsp://{user}:{pwd}@{config.dvr_ip}:{config.rtsp_port}/PSIA/Streaming/channels/{ch}"


def snapshot_url(config: DvrConfig, ch: int) -> str:
    return f"{config.base_url}/PSIA/Streaming/channels/{ch}/picture"


def row_mask_for_cols(cols: int) -> int:
    if cols >= 32:
        return 0xFFFFFFFF
    return (1 << cols) - 1


def format_mb(mb: int) -> str:
    if mb >= 1024:
        return f"{mb / 1024.0:.1f} GB ({mb} MB)"
    return f"{mb} MB"


def format_dvr_timestamp(iso_str: Optional[str]) -> str:
    """
    Format a timestamp returned by Swann DVR4-1525 PSIA search results.

    DVR4-1525 firmware V2.2.12 stamps <startTime>/<endTime> in DVR LOCAL wall-clock
    time while appending a literal 'Z' suffix (it does NOT convert to UTC).
    Strip the misleading 'Z' and display the wall-clock time as-is.
    """
    if not iso_str:
        return "unknown"
    cleaned = iso_str.strip()
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1]
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_str


def format_local_iso(iso_utc: Optional[str]) -> str:
    if not iso_utc:
        return "unknown"
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_utc


def clip_duration_str(start_iso: Optional[str], end_iso: Optional[str]) -> str:
    if not start_iso or not end_iso:
        return ""
    try:
        s0 = start_iso.strip().rstrip("Zz")
        s1 = end_iso.strip().rstrip("Zz")
        t0 = datetime.fromisoformat(s0)
        t1 = datetime.fromisoformat(s1)
        secs = max(0, int((t1 - t0).total_seconds()))
        h, rem = divmod(secs, 3600)
        m, s = divmod(rem, 60)
        if h > 0:
            return f"{h:d}:{m:02d}:{s:02d}"
        return f"{m:02d}:{s:02d}"
    except ValueError:
        return ""


def strip_ns(root: ET.Element) -> None:
    """Strip XML namespaces in-place so ElementTree lookups stay simple."""
    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]


def _extract_size_bytes(playback_uri: str) -> Optional[int]:
    try:
        qs = parse_qs(urlparse(playback_uri).query)
        size_vals = qs.get("size")
        if size_vals:
            return int(size_vals[0])
    except (ValueError, TypeError):
        pass
    return None


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    """Simple pretty-printer compatible with Python 3.9+."""
    ET.indent(elem, space="  ", level=level)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class DeviceInfo:
    device_name: str = ""
    model: str = ""
    serial_number: str = ""
    mac_address: str = ""
    firmware_version: str = ""
    firmware_released_date: str = ""
    raw: str = ""


@dataclass
class DvrTimeInfo:
    time_mode: str = ""
    local_time: str = ""
    time_zone: str = ""
    raw: str = ""


@dataclass
class NtpServerInfo:
    host: str = ""
    port: str = ""
    interval: str = ""


@dataclass
class RecordingClip:
    channel: int
    uri: str
    start: str
    end: str
    size_bytes: Optional[int] = None

    @property
    def camera(self) -> int:
        return self.channel // 100

    @property
    def default_filename(self) -> str:
        safe_start = (self.start or "unknown").replace(":", "-")
        safe_end = (self.end or "unknown").replace(":", "-")
        return f"ch{self.channel}_{safe_start}_to_{safe_end}.mpg"


@dataclass
class HddInfo:
    id: int = 0
    name: str = ""
    type: str = ""
    status: str = ""
    property: str = ""
    capacity_mb: int = 0
    free_mb: int = 0


@dataclass
class FormatStatus:
    formatting: bool = False
    percent: int = 0


@dataclass
class MotionConfig:
    channel: int = 1
    enabled: bool = False
    sensitivity: int = 40
    rows: int = 15
    cols: int = 22
    row_masks: List[int] = field(default_factory=lambda: [0] * 15)


@dataclass
class NotificationItem:
    id: str = ""
    method: str = ""
    extra_tag: str = ""
    extra_value: str = ""


@dataclass
class TriggerConfig:
    id: str = ""
    event_type: str = ""
    video_input_channel_id: int = 0
    notifications: List[NotificationItem] = field(default_factory=list)

    def has_method(self, method: str) -> bool:
        target = method.lower()
        return any(n.method.lower() == target for n in self.notifications)

    def has_record_channel(self, ch: int) -> bool:
        target = str(ch)
        return any(
            n.method == "record" and n.extra_value == target for n in self.notifications
        )


@dataclass
class ScheduleRange:
    day_of_week: int = 1  # 1 = Mon .. 7 = Sun
    enabled: bool = False
    begin_time: str = "00:00:00"
    end_time: str = "24:00:00"


@dataclass
class ScheduleConfig:
    id: str = ""
    event_type: str = ""
    video_input_channel_id: int = 1
    days: List[ScheduleRange] = field(
        default_factory=lambda: [ScheduleRange(day_of_week=i + 1) for i in range(7)]
    )
    holiday_ranges: List[Tuple[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Pure XML parsers & serializers (matching verified DVR4-1525 payloads)
# ---------------------------------------------------------------------------

def parse_response_status(data: bytes) -> Tuple[Optional[str], Optional[str]]:
    if not data:
        return None, None
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None, None
    strip_ns(root)
    code = root.findtext(".//statusCode")
    status_str = root.findtext(".//statusString")
    return (code.strip() if code else None, status_str.strip() if status_str else None)


def parse_device_info_xml(data: bytes) -> DeviceInfo:
    root = ET.fromstring(data)
    strip_ns(root)
    return DeviceInfo(
        device_name=(root.findtext("deviceName") or "").strip(),
        model=(root.findtext("model") or "").strip(),
        serial_number=(root.findtext("serialNumber") or "").strip(),
        mac_address=(root.findtext("macAddress") or "").strip(),
        firmware_version=(root.findtext("firmwareVersion") or "").strip(),
        firmware_released_date=(root.findtext("firmwareReleasedDate") or "").strip(),
        raw=data.decode("utf-8", errors="replace").strip(),
    )


def parse_time_xml(data: bytes) -> DvrTimeInfo:
    root = ET.fromstring(data)
    strip_ns(root)
    return DvrTimeInfo(
        time_mode=(root.findtext("timeMode") or "").strip(),
        local_time=(root.findtext("localTime") or "").strip(),
        time_zone=(root.findtext("timeZone") or "").strip(),
        raw=data.decode("utf-8", errors="replace").strip(),
    )


def parse_ntp_servers_xml(data: bytes) -> List[NtpServerInfo]:
    root = ET.fromstring(data)
    strip_ns(root)
    servers: List[NtpServerInfo] = []
    for srv in root.findall(".//NTPServer"):
        host = (srv.findtext("hostName") or srv.findtext("ipAddress") or "").strip()
        port = (srv.findtext("portNo") or "").strip()
        interval = (srv.findtext(".//synchronizeInterval") or "").strip()
        if host:
            servers.append(NtpServerInfo(host=host, port=port, interval=interval))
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


def build_time_xml(mode: str, tz_str: str, local_dt: Optional[datetime] = None) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Time version="1.0" xmlns="urn:psialliance-org">',
        f"  <timeMode>{xml_escape(mode)}</timeMode>",
    ]
    if mode == "manual" and local_dt is not None:
        dt_str = local_dt.strftime("%Y-%m-%dT%H:%M:%S")
        lines.append(f"  <localTime>{dt_str}</localTime>")
    lines.append(f"  <timeZone>{xml_escape(tz_str)}</timeZone>")
    lines.append("</Time>")
    return "\n".join(lines)


def parse_motion_xml(data: bytes, fallback_channel: int = 1) -> MotionConfig:
    cfg = MotionConfig(channel=fallback_channel)
    root = ET.fromstring(data)
    strip_ns(root)

    id_text = root.findtext("id")
    if id_text and id_text.strip().isdigit():
        cfg.channel = int(id_text.strip())

    enabled_text = (root.findtext("enabled") or "").strip().lower()
    cfg.enabled = enabled_text == "true"

    sens_text = (root.findtext("sensitivityLevel") or "").strip()
    if sens_text:
        try:
            cfg.sensitivity = int(sens_text)
        except ValueError:
            pass

    rows_text = (root.findtext(".//rowGranularity") or "").strip()
    cols_text = (root.findtext(".//columnGranularity") or "").strip()
    if rows_text:
        try:
            cfg.rows = max(1, int(rows_text))
        except ValueError:
            pass
    if cols_text:
        try:
            cfg.cols = max(1, min(32, int(cols_text)))
        except ValueError:
            pass

    full_mask = row_mask_for_cols(cfg.cols)
    rows_map: dict[int, int] = {}
    for b in root.findall(".//bins"):
        r_text = (b.findtext("rowNum") or "").strip()
        v_text = (b.findtext("value") or "").strip()
        try:
            row_num = int(r_text)
            signed_val = int(v_text)
            rows_map[row_num] = (signed_val & 0xFFFFFFFF) & full_mask
        except ValueError:
            continue

    cfg.row_masks = [rows_map.get(r, 0) for r in range(1, cfg.rows + 1)]
    return cfg


def serialize_motion_xml(cfg: MotionConfig) -> bytes:
    root = ET.Element(
        "MotionDetection",
        attrib={"version": "1.0", "xmlns": "urn:selfextension:psiaext-ver10-xsd"},
    )
    ET.SubElement(root, "id").text = str(cfg.channel)
    ET.SubElement(root, "enabled").text = "true" if cfg.enabled else "false"
    ET.SubElement(root, "sensitivityLevel").text = str(cfg.sensitivity)

    gran = ET.SubElement(root, "granularity")
    ET.SubElement(gran, "rowGranularity").text = str(cfg.rows)
    ET.SubElement(gran, "columnGranularity").text = str(cfg.cols)

    full_mask = row_mask_for_cols(cfg.cols)
    bins_list = ET.SubElement(root, "binsList")
    for r in range(cfg.rows):
        mask = (cfg.row_masks[r] if r < len(cfg.row_masks) else 0) & full_mask
        # DVR represents a fully selected row as -1 (0xFFFFFFFF)
        if mask == full_mask:
            val = -1
        else:
            # Signed 32-bit representation matching Qt qint32
            val = mask - 0x100000000 if mask >= 0x80000000 else mask
        bins = ET.SubElement(bins_list, "bins")
        ET.SubElement(bins, "rowNum").text = str(r + 1)
        ET.SubElement(bins, "value").text = str(val)

    _indent_xml(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def parse_trigger_xml(data: bytes) -> TriggerConfig:
    cfg = TriggerConfig()
    root = ET.fromstring(data)
    strip_ns(root)

    cfg.id = (root.findtext("id") or "").strip()
    cfg.event_type = (root.findtext("eventType") or "").strip()
    vid_text = (root.findtext("videoInputChannelID") or "").strip()
    if vid_text.isdigit():
        cfg.video_input_channel_id = int(vid_text)

    for notif in root.findall(".//EventTriggerNotification"):
        nid = (notif.findtext("id") or "").strip()
        method = (notif.findtext("notificationMethod") or "").strip()
        extra_tag = ""
        extra_val = ""
        for tag in ("videoInputID", "outputIOPortID"):
            val = notif.findtext(tag)
            if val is not None and val.strip():
                extra_tag = tag
                extra_val = val.strip()
                break
        if method:
            cfg.notifications.append(
                NotificationItem(
                    id=nid, method=method, extra_tag=extra_tag, extra_value=extra_val
                )
            )
    return cfg


def serialize_trigger_xml(cfg: TriggerConfig) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<EventTrigger xmlns:hik="urn:selfextension:psiaext-ver10-xsd">',
        f"  <id>{xml_escape(cfg.id)}</id>",
        f"  <eventType>{xml_escape(cfg.event_type)}</eventType>",
    ]
    if cfg.video_input_channel_id > 0:
        lines.append(
            f"  <videoInputChannelID>{cfg.video_input_channel_id}</videoInputChannelID>"
        )
    lines.append("  <EventTriggerNotificationList>")
    for n in cfg.notifications:
        lines.append("    <EventTriggerNotification>")
        lines.append(f"      <id>{xml_escape(n.id)}</id>")
        lines.append(
            f"      <notificationMethod>{xml_escape(n.method)}</notificationMethod>"
        )
        if n.extra_tag and n.extra_value:
            lines.append(
                f"      <{n.extra_tag}>{xml_escape(n.extra_value)}</{n.extra_tag}>"
            )
        lines.append("    </EventTriggerNotification>")
    lines.append("  </EventTriggerNotificationList>")
    lines.append("</EventTrigger>")
    return "\n".join(lines).encode("utf-8")


def parse_schedule_xml(data: bytes) -> ScheduleConfig:
    cfg = ScheduleConfig()
    root = ET.fromstring(data)
    strip_ns(root)

    cfg.id = (root.findtext("id") or "").strip()
    cfg.event_type = (root.findtext("eventType") or "").strip()
    vid_text = (root.findtext("videoInputChannelID") or "").strip()
    if vid_text.isdigit():
        cfg.video_input_channel_id = int(vid_text)

    time_list = root.find("TimeBlockList")
    if time_list is not None:
        for block in time_list.findall("TimeBlock"):
            day_text = (block.findtext("dayOfWeek") or "").strip()
            begin = (block.findtext(".//beginTime") or "").strip()
            end = (block.findtext(".//endTime") or "").strip()
            try:
                day_num = int(day_text)
            except ValueError:
                continue
            if 1 <= day_num <= 7 and begin and end:
                day_entry = cfg.days[day_num - 1]
                if not day_entry.enabled:
                    day_entry.enabled = True
                    day_entry.begin_time = begin
                    day_entry.end_time = end

    holiday_list = root.find("HolidayBlockList")
    if holiday_list is not None:
        for block in holiday_list.findall("TimeBlock"):
            begin = (block.findtext(".//beginTime") or "").strip()
            end = (block.findtext(".//endTime") or "").strip()
            if begin and end:
                cfg.holiday_ranges.append((begin, end))

    return cfg


def serialize_schedule_xml(cfg: ScheduleConfig) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<EventSchedule xmlns:hik="urn:selfextension:psiaext-ver10-xsd">',
        f"  <id>{xml_escape(cfg.id)}</id>",
        f"  <eventType>{xml_escape(cfg.event_type)}</eventType>",
    ]
    if cfg.video_input_channel_id > 0:
        lines.append(
            f"  <videoInputChannelID>{cfg.video_input_channel_id}</videoInputChannelID>"
        )
    lines.append("  <TimeBlockList>")
    for d in cfg.days:
        if not d.enabled:
            continue
        lines.append("    <TimeBlock>")
        lines.append(f"      <dayOfWeek>{d.day_of_week}</dayOfWeek>")
        lines.append("      <TimeRange>")
        lines.append(f"        <beginTime>{xml_escape(d.begin_time)}</beginTime>")
        lines.append(f"        <endTime>{xml_escape(d.end_time)}</endTime>")
        lines.append("      </TimeRange>")
        lines.append("    </TimeBlock>")
    lines.append("  </TimeBlockList>")
    lines.append("  <HolidayBlockList>")
    for begin, end in cfg.holiday_ranges:
        lines.append("    <TimeBlock>")
        lines.append("      <TimeRange>")
        lines.append(f"        <beginTime>{xml_escape(begin)}</beginTime>")
        lines.append(f"        <endTime>{xml_escape(end)}</endTime>")
        lines.append("      </TimeRange>")
        lines.append("    </TimeBlock>")
    lines.append("  </HolidayBlockList>")
    lines.append("</EventSchedule>")
    return "\n".join(lines).encode("utf-8")


def parse_hdd_list_xml(data: bytes) -> List[HddInfo]:
    root = ET.fromstring(data)
    strip_ns(root)
    hdds: List[HddInfo] = []
    for elem in root.findall(".//hdd"):
        hid = int((elem.findtext("id") or "0").strip() or 0)
        if hid <= 0:
            continue
        hdds.append(
            HddInfo(
                id=hid,
                name=(elem.findtext("hddName") or "").strip(),
                type=(elem.findtext("hddType") or "").strip(),
                status=(elem.findtext("status") or "").strip(),
                property=(elem.findtext("property") or "").strip(),
                capacity_mb=int((elem.findtext("capacity") or "0").strip() or 0),
                free_mb=int((elem.findtext("freeSpace") or "0").strip() or 0),
            )
        )
    return hdds


def parse_format_status_xml(data: bytes) -> Optional[FormatStatus]:
    root = ET.fromstring(data)
    strip_ns(root)
    # DVR firmware spells this <formating> (one 't')
    fmt_elem = root.find(".//formating")
    if fmt_elem is None:
        fmt_elem = root.find(".//formatting")
    pct_elem = root.find(".//percent")
    if fmt_elem is None and pct_elem is None:
        return None
    formatting = (fmt_elem.text or "").strip().lower() == "true" if fmt_elem is not None else False
    try:
        percent = max(0, min(100, int((pct_elem.text or "0").strip()))) if pct_elem is not None else 0
    except ValueError:
        percent = 0
    return FormatStatus(formatting=formatting, percent=percent)


# ---------------------------------------------------------------------------
# HTTP Client (thread-safe per-call sessions with Digest -> Basic fallback)
# ---------------------------------------------------------------------------

class DvrApiError(RuntimeError):
    """Raised when the DVR returns an HTTP or PSIA status error."""


class DvrClient:
    """Stateless-per-request HTTP client so worker threads never contend on a Session."""

    def __init__(self, config: DvrConfig):
        self.config = config
        self._prefer_basic = False

    def _make_session(self) -> requests.Session:
        session = requests.Session()
        if self._prefer_basic:
            session.auth = HTTPBasicAuth(self.config.username, self.config.password)
        else:
            session.auth = HTTPDigestAuth(self.config.username, self.config.password)
        return session

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | str | None = None,
        headers: dict | None = None,
        timeout: float | Tuple[float, float] = 10,
        stream: bool = False,
    ) -> requests.Response:
        url = f"{self.config.base_url}{path}"
        session = self._make_session()
        try:
            r = session.request(
                method, url, data=data, headers=headers, timeout=timeout, stream=stream
            )
            if r.status_code == 401 and not self._prefer_basic:
                r.close()
                self._prefer_basic = True
                session.auth = HTTPBasicAuth(self.config.username, self.config.password)
                r = session.request(
                    method, url, data=data, headers=headers, timeout=timeout, stream=stream
                )
            r.raise_for_status()
            return r
        except requests.exceptions.RequestException:
            session.close()
            raise

    def _check_psia_status(self, data: bytes, label: str) -> None:
        code, status_str = parse_response_status(data)
        if code is not None and code != "1":
            raise DvrApiError(f"{label} failed: DVR returned {status_str or 'error'} (statusCode={code})")

    # --- Device info ---
    def get_device_info(self) -> DeviceInfo:
        r = self._request("GET", DEVICE_INFO_PATH, timeout=8)
        try:
            return parse_device_info_xml(r.content)
        finally:
            r.close()

    # --- Snapshot ---
    def get_snapshot(self, ch: int, timeout: float = 5.0) -> bytes:
        r = self._request("GET", f"/PSIA/Streaming/channels/{ch}/picture", timeout=timeout)
        try:
            return r.content
        finally:
            r.close()

    # --- Time & NTP ---
    def get_time(self) -> DvrTimeInfo:
        r = self._request("GET", TIME_PATH, timeout=10)
        try:
            return parse_time_xml(r.content)
        finally:
            r.close()

    def get_ntp_servers(self) -> List[NtpServerInfo]:
        r = self._request("GET", NTP_SERVERS_PATH, timeout=10)
        try:
            return parse_ntp_servers_xml(r.content)
        finally:
            r.close()

    def set_time(self, xml_payload: str) -> Tuple[Optional[str], Optional[str]]:
        r = self._request(
            "PUT",
            TIME_PATH,
            data=xml_payload.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=UTF-8"},
            timeout=10,
        )
        try:
            code, status_str = parse_response_status(r.content)
            self._check_psia_status(r.content, "Update time")
            return code, status_str
        finally:
            r.close()

    # --- Motion Detection, Triggers, Schedules ---
    def get_motion(self, ch: int) -> MotionConfig:
        r = self._request("GET", f"/PSIA/Custom/SelfExt/MotionDetection/{ch}", timeout=8)
        try:
            return parse_motion_xml(r.content, fallback_channel=ch)
        finally:
            r.close()

    def put_motion(self, cfg: MotionConfig) -> None:
        r = self._request(
            "PUT",
            f"/PSIA/Custom/SelfExt/MotionDetection/{cfg.channel}",
            data=serialize_motion_xml(cfg),
            headers={"Content-Type": "application/xml; charset=UTF-8"},
            timeout=10,
        )
        try:
            self._check_psia_status(r.content, f"Save MotionDetection ch {cfg.channel}")
        finally:
            r.close()

    def get_trigger(self, trigger_id: str) -> TriggerConfig:
        r = self._request(
            "GET", f"/PSIA/Custom/SelfExt/Event/triggers/{trigger_id}", timeout=8
        )
        try:
            cfg = parse_trigger_xml(r.content)
            if not cfg.id:
                cfg.id = trigger_id
                cfg.event_type = trigger_id
            return cfg
        finally:
            r.close()

    def put_trigger(self, cfg: TriggerConfig) -> None:
        r = self._request(
            "PUT",
            f"/PSIA/Custom/SelfExt/Event/triggers/{cfg.id}",
            data=serialize_trigger_xml(cfg),
            headers={"Content-Type": "application/xml; charset=UTF-8"},
            timeout=10,
        )
        try:
            self._check_psia_status(r.content, f"Save trigger {cfg.id}")
        finally:
            r.close()

    def get_schedule(self, ch: int) -> ScheduleConfig:
        r = self._request(
            "GET", f"/PSIA/Custom/SelfExt/Event/schedules/VMD_video{ch}", timeout=8
        )
        try:
            return parse_schedule_xml(r.content)
        finally:
            r.close()

    def put_schedule(self, ch: int, cfg: ScheduleConfig) -> None:
        r = self._request(
            "PUT",
            f"/PSIA/Custom/SelfExt/Event/schedules/VMD_video{ch}",
            data=serialize_schedule_xml(cfg),
            headers={"Content-Type": "application/xml; charset=UTF-8"},
            timeout=10,
        )
        try:
            self._check_psia_status(r.content, f"Save schedule VMD_video{ch}")
        finally:
            r.close()

    # --- Storage / HDD ---
    def get_hdds(self) -> List[HddInfo]:
        r = self._request("GET", STORAGE_HDD_PATH, timeout=8)
        try:
            return parse_hdd_list_xml(r.content)
        finally:
            r.close()

    def format_hdd(self, hdd_id: int) -> None:
        r = self._request(
            "PUT",
            f"{STORAGE_HDD_PATH}/{hdd_id}/format",
            data=b"",
            headers={"Content-Type": "application/xml; charset=UTF-8"},
            timeout=15,
        )
        try:
            self._check_psia_status(r.content, f"Format HDD {hdd_id}")
        finally:
            r.close()

    def get_hdd_format_status(self, hdd_id: int) -> Optional[FormatStatus]:
        r = self._request(
            "GET", f"{STORAGE_HDD_PATH}/{hdd_id}/formatStatus", timeout=8
        )
        try:
            return parse_format_status_xml(r.content)
        finally:
            r.close()

    # --- Recordings Search & Download ---
    def search_recordings(
        self, start_utc_iso: str, end_utc_iso: str, track_id: int
    ) -> List[RecordingClip]:
        """Query the DVR for recorded video segments across all pages."""
        headers = {"Content-Type": "application/xml"}
        results: List[RecordingClip] = []
        position = 0

        while True:
            xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<CMSearchDescription>
    <searchID>12345678-1234-1234-1234-123456789012</searchID>
    <trackList>
        <trackID>{track_id}</trackID>
    </trackList>
    <timeSpanList>
        <timeSpan>
            <startTime>{start_utc_iso}</startTime>
            <endTime>{end_utc_iso}</endTime>
        </timeSpan>
    </timeSpanList>
    <maxResults>{MAX_SEARCH_RESULTS}</maxResults>
    <searchResultPostion>{position}</searchResultPostion>
    <metadataList>
        <metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor>
    </metadataList>
</CMSearchDescription>"""

            r = self._request(
                "POST", SEARCH_PATH, data=xml_payload.encode("utf-8"), headers=headers, timeout=15
            )
            try:
                root = ET.fromstring(r.content)
            finally:
                r.close()

            strip_ns(root)
            items = root.findall(".//searchMatchItem")
            for item in items:
                playback_uri = item.findtext(".//playbackURI")
                start = item.findtext(".//startTime") or ""
                end = item.findtext(".//endTime") or ""
                if playback_uri:
                    results.append(
                        RecordingClip(
                            channel=track_id,
                            uri=playback_uri,
                            start=start,
                            end=end,
                            size_bytes=_extract_size_bytes(playback_uri),
                        )
                    )

            status = (root.findtext(".//responseStatusStrg") or "").upper()
            if status != "MORE" or not items:
                break
            position += len(items)

        return results

    def download_recording(
        self,
        playback_uri: str,
        filepath: str,
        progress_cb: Optional[Callable[[int, Optional[int]], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Tuple[int, Optional[int]]:
        """Stream a recording from the DVR to disk with optional progress and cancel support."""
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        escaped_uri = xml_escape(playback_uri)
        xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<downloadRequest>
    <playbackURI>{escaped_uri}</playbackURI>
</downloadRequest>"""

        r = self._request(
            "POST",
            DOWNLOAD_PATH,
            data=xml_payload.encode("utf-8"),
            headers={"Content-Type": "application/xml"},
            timeout=(10, 60),
            stream=True,
        )
        written = 0
        expected_hdr = r.headers.get("Content-Length")
        expected = int(expected_hdr) if expected_hdr and expected_hdr.isdigit() else None
        cancelled = False
        try:
            with open(filepath, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 128):
                    if cancel_check and cancel_check():
                        cancelled = True
                        break
                    if chunk:
                        f.write(chunk)
                        written += len(chunk)
                        if progress_cb:
                            progress_cb(written, expected)
        finally:
            r.close()

        if cancelled:
            try:
                os.remove(filepath)
            except OSError:
                pass
            raise InterruptedError("Download cancelled by user.")

        return written, expected


def local_window_to_dvr_iso(
    local_start: datetime, local_end: datetime
) -> Tuple[str, str]:
    """
    Format a local wall-clock time window for Swann DVR4-1525 PSIA search.

    Firmware V2.2.12 expects DVR local wall-clock timestamps with a literal 'Z'
    suffix (e.g. '2026-12-25T17:00:00Z' means 5:00 PM DVR local time, not UTC).
    """
    return (
        local_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        local_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def local_window_to_utc_iso(
    local_start: datetime, local_end: datetime
) -> Tuple[str, str]:
    """Convert naive or aware local datetimes into UTC ISO 'YYYY-MM-DDTHH:MM:SSZ'."""
    if local_start.tzinfo is None:
        local_start = local_start.astimezone()
    if local_end.tzinfo is None:
        local_end = local_end.astimezone()
    return (
        local_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        local_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
