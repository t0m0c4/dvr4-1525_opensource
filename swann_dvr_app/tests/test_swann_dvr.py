"""Unit and Qt UI smoke tests for Swann DVR Studio."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from swann_dvr.config import DvrConfig, find_ffmpeg
from swann_dvr.dvr_client import (
    DvrClient,
    MotionConfig,
    NotificationItem,
    ScheduleConfig,
    ScheduleRange,
    TriggerConfig,
    build_posix_tz,
    build_time_xml,
    channel_id,
    clip_duration_str,
    format_dvr_timestamp,
    local_window_to_dvr_iso,
    parse_device_info_xml,
    parse_format_status_xml,
    parse_hdd_list_xml,
    parse_motion_xml,
    parse_ntp_servers_xml,
    parse_response_status,
    parse_schedule_xml,
    parse_time_xml,
    parse_trigger_xml,
    row_mask_for_cols,
    rtsp_url,
    serialize_motion_xml,
    serialize_schedule_xml,
    serialize_trigger_xml,
)


class TestConfigAndUrls(unittest.TestCase):
    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            orig = DvrConfig(
                dvr_ip="10.0.0.50",
                http_port=8085,
                rtsp_port=1554,
                username="root",
                password="s@cret/pass",
                web_port=9090,
            )
            orig.save(cfg_path)
            loaded = DvrConfig.load(cfg_path)
            self.assertEqual(loaded.dvr_ip, "10.0.0.50")
            self.assertEqual(loaded.http_port, 8085)
            self.assertEqual(loaded.rtsp_port, 1554)
            self.assertEqual(loaded.username, "root")
            self.assertEqual(loaded.password, "s@cret/pass")
            self.assertEqual(loaded.web_port, 9090)

            url = rtsp_url(loaded, channel_id(2, True))
            self.assertEqual(
                url, "rtsp://root:s%40cret%2Fpass@10.0.0.50:1554/PSIA/Streaming/channels/202"
            )

    def test_ffmpeg_discovery(self):
        # Parent repo contains ffmpeg.exe on Windows dev setup; either way must return str
        found = find_ffmpeg()
        self.assertIsInstance(found, str)


class TestXmlModels(unittest.TestCase):
    def test_motion_roundtrip_and_full_row_negative_one(self):
        full22 = row_mask_for_cols(22)
        cfg = MotionConfig(
            channel=2,
            enabled=True,
            sensitivity=65,
            rows=15,
            cols=22,
            row_masks=[full22, 0, 0b10101] + [0] * 12,
        )
        raw = serialize_motion_xml(cfg)
        self.assertIn(b"<value>-1</value>", raw)

        parsed = parse_motion_xml(raw, fallback_channel=1)
        self.assertEqual(parsed.channel, 2)
        self.assertTrue(parsed.enabled)
        self.assertEqual(parsed.sensitivity, 65)
        self.assertEqual(parsed.rows, 15)
        self.assertEqual(parsed.cols, 22)
        self.assertEqual(parsed.row_masks[0], full22)
        self.assertEqual(parsed.row_masks[1], 0)
        self.assertEqual(parsed.row_masks[2], 0b10101)

    def test_trigger_roundtrip_preserves_extra_tags(self):
        cfg = TriggerConfig(
            id="VMD-1",
            event_type="VMD",
            video_input_channel_id=1,
            notifications=[
                NotificationItem(id="beep", method="beep"),
                NotificationItem(
                    id="record-1",
                    method="record",
                    extra_tag="videoInputID",
                    extra_value="1",
                ),
                NotificationItem(
                    id="io-1",
                    method="IO",
                    extra_tag="outputIOPortID",
                    extra_value="1",
                ),
            ],
        )
        raw = serialize_trigger_xml(cfg)
        parsed = parse_trigger_xml(raw)
        self.assertEqual(parsed.id, "VMD-1")
        self.assertEqual(parsed.video_input_channel_id, 1)
        self.assertTrue(parsed.has_method("beep"))
        self.assertTrue(parsed.has_record_channel(1))
        self.assertFalse(parsed.has_record_channel(2))
        self.assertTrue(any(n.extra_tag == "outputIOPortID" for n in parsed.notifications))

    def test_schedule_roundtrip_preserves_holidays(self):
        days = [ScheduleRange(day_of_week=i + 1, enabled=(i in (0, 6))) for i in range(7)]
        days[0].begin_time = "08:00:00"
        days[0].end_time = "18:00:00"
        cfg = ScheduleConfig(
            id="VMD_video3",
            event_type="VMD",
            video_input_channel_id=3,
            days=days,
            holiday_ranges=[("09:00:00", "17:00:00")],
        )
        raw = serialize_schedule_xml(cfg)
        parsed = parse_schedule_xml(raw)
        self.assertEqual(parsed.id, "VMD_video3")
        self.assertTrue(parsed.days[0].enabled)
        self.assertEqual(parsed.days[0].begin_time, "08:00:00")
        self.assertFalse(parsed.days[1].enabled)
        self.assertTrue(parsed.days[6].enabled)
        self.assertEqual(parsed.holiday_ranges, [("09:00:00", "17:00:00")])

    def test_hdd_and_format_status_parsing(self):
        hdd_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <hddList xmlns="urn:selfextension:psiaext-ver10-xsd">
          <hdd>
            <id>1</id><hddName>hdd1</hddName><hddType>SATA</hddType>
            <status>ok</status><property>RW</property>
            <capacity>953869</capacity><freeSpace>0</freeSpace>
          </hdd>
        </hddList>"""
        hdds = parse_hdd_list_xml(hdd_xml)
        self.assertEqual(len(hdds), 1)
        self.assertEqual(hdds[0].capacity_mb, 953869)
        self.assertEqual(hdds[0].free_mb, 0)

        # Firmware typo <formating> (one 't')
        fmt_xml = b"""<formatStatus><formating>true</formating><percent>42</percent></formatStatus>"""
        st = parse_format_status_xml(fmt_xml)
        self.assertIsNotNone(st)
        self.assertTrue(st.formatting)
        self.assertEqual(st.percent, 42)

    def test_time_posix_tz_and_parsers(self):
        est = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone(timedelta(hours=-5)))
        self.assertEqual(build_posix_tz(est, enable_dst=False), "CST+5:00:00")
        self.assertTrue(build_posix_tz(est, enable_dst=True).startswith("CST+5:00:00DST"))

        cet = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone(timedelta(hours=1)))
        self.assertEqual(build_posix_tz(cet, enable_dst=False), "CST-1:00:00")

        xml_str = build_time_xml("manual", "CST+5:00:00", local_dt=datetime(2026, 12, 25, 14, 30, 0))
        parsed = parse_time_xml(xml_str.encode("utf-8"))
        self.assertEqual(parsed.time_mode, "manual")
        self.assertEqual(parsed.local_time, "2026-12-25T14:30:00")
        self.assertEqual(parsed.time_zone, "CST+5:00:00")

        ntp_xml = b"""<NTPServerList><NTPServer><hostName>time.nist.gov</hostName>
        <portNo>123</portNo><synchronizeInterval>60</synchronizeInterval></NTPServer></NTPServerList>"""
        servers = parse_ntp_servers_xml(ntp_xml)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0].host, "time.nist.gov")

        info_xml = b"""<DeviceInfo><deviceName>Swann</deviceName><model>DVR4-1525</model>
        <firmwareVersion>V2.2.12</firmwareVersion></DeviceInfo>"""
        info = parse_device_info_xml(info_xml)
        self.assertEqual(info.model, "DVR4-1525")

        code, s = parse_response_status(b"<ResponseStatus><statusCode>1</statusCode><statusString>OK</statusString></ResponseStatus>")
        self.assertEqual((code, s), ("1", "OK"))

    def test_dvr_local_search_and_display_timestamps(self):
        # DVR4-1525 firmware uses DVR local wall-clock time with a literal 'Z' suffix
        s, e = local_window_to_dvr_iso(
            datetime(2026, 12, 25, 0, 0, 0),
            datetime(2026, 12, 25, 23, 59, 59),
        )
        self.assertEqual(s, "2026-12-25T00:00:00Z")
        self.assertEqual(e, "2026-12-25T23:59:59Z")
        self.assertEqual(format_dvr_timestamp("2026-12-25T17:27:57Z"), "2026-12-25 17:27:57")
        self.assertEqual(
            clip_duration_str("2026-12-25T17:27:57Z", "2026-12-25T17:28:24Z"),
            "00:27",
        )


class TestMockDvrClient(unittest.TestCase):
    def test_search_pagination_and_download(self):
        class MockHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if self.path == "/PSIA/ContentMgmt/search":
                    if b"<searchResultPostion>0</searchResultPostion>" in body:
                        resp = b"""<CMSearchResult>
                          <responseStatusStrg>MORE</responseStatusStrg>
                          <matchList><searchMatchItem>
                            <timeSpan><startTime>2026-12-21T06:00:00Z</startTime><endTime>2026-12-21T06:05:00Z</endTime></timeSpan>
                            <mediaSegmentDescriptor><playbackURI>rtsp://dvr/clip1?size=1024</playbackURI></mediaSegmentDescriptor>
                          </searchMatchItem></matchList>
                        </CMSearchResult>"""
                    else:
                        resp = b"""<CMSearchResult>
                          <responseStatusStrg>OK</responseStatusStrg>
                          <matchList><searchMatchItem>
                            <timeSpan><startTime>2026-12-21T06:05:00Z</startTime><endTime>2026-12-21T06:10:00Z</endTime></timeSpan>
                            <mediaSegmentDescriptor><playbackURI>rtsp://dvr/clip2?size=2048</playbackURI></mediaSegmentDescriptor>
                          </searchMatchItem></matchList>
                        </CMSearchResult>"""
                    self.send_response(200)
                    self.send_header("Content-Type", "application/xml")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                elif self.path == "/PSIA/Custom/SelfExt/ContentMgmt/download":
                    payload = b"MPEG-PS-DEMO-DATA" * 64
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        server = HTTPServer(("127.0.0.1", 0), MockHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            cfg = DvrConfig(dvr_ip="127.0.0.1", http_port=port)
            client = DvrClient(cfg)
            clips = client.search_recordings(
                "2026-12-21T00:00:00Z", "2026-12-21T23:59:59Z", 101
            )
            self.assertEqual(len(clips), 2)
            self.assertEqual(clips[0].size_bytes, 1024)
            self.assertEqual(clips[1].size_bytes, 2048)

            with tempfile.TemporaryDirectory() as tmp:
                out_file = os.path.join(tmp, clips[0].default_filename)
                seen_progress = []
                written, expected = client.download_recording(
                    clips[0].uri,
                    out_file,
                    progress_cb=lambda w, e: seen_progress.append((w, e)),
                )
                self.assertEqual(written, expected)
                self.assertTrue(os.path.isfile(out_file))
                self.assertTrue(seen_progress)
        finally:
            server.shutdown()
            server.server_close()


class TestQtUiSmoke(unittest.TestCase):
    def test_mainwindow_and_all_tabs_instantiate(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed in this Python environment")

        from swann_dvr.ui.main_window import MainWindow
        from swann_dvr.ui.settings_dialog import ConnectionSettingsDialog

        app = QApplication.instance() or QApplication([])
        cfg = DvrConfig()
        win = MainWindow(cfg, auto_start_live=False)
        try:
            self.assertEqual(win.tabs.count(), 7)

            # Live view layout switching & zoom
            win.live_tab.set_layout_count(2)
            win.live_tab.toggle_zoom(1)
            self.assertEqual(win.live_tab._layout_count, 1)
            win.live_tab.toggle_zoom(0)
            self.assertEqual(win.live_tab._layout_count, 2)

            # Motion grid painting state
            win.motion_tab.grid.set_all_cells(True)
            self.assertEqual(win.motion_tab.grid.row_masks()[0], row_mask_for_cols(22))
            win.motion_tab.grid.set_all_cells(False)
            self.assertEqual(win.motion_tab.grid.row_masks()[0], 0)

            # Time tab XML preview
            self.assertIn("<Time ", win.time_tab.preview_box.toPlainText())

            # Settings dialog builds updated config
            dlg = ConnectionSettingsDialog(cfg, win)
            dlg.ip_edit.setText("192.168.1.99")
            updated = dlg.build_config()
            self.assertEqual(updated.dvr_ip, "192.168.1.99")
            dlg.close()

            app.processEvents()
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
