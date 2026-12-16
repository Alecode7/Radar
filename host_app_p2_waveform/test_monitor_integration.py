"""Offline UI integration tests; all output is retained in a task evidence folder."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

try:
    from . import app as app_module
    from .parsers import parse_sleep_line
    from .target_position import parse_target_line
except ImportError:
    import app as app_module
    from parsers import parse_sleep_line
    from target_position import parse_target_line

EVIDENCE = Path("D:/REA/workspace/host-ui-upgrade-20261027/test-output")


class MonitorIntegrationTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        self.output = Path(tempfile.mkdtemp(prefix="ui-", dir=EVIDENCE))
        self.patch_log = patch.object(app_module, "LOG_DIR", self.output)
        self.patch_ports = patch.object(app_module.HostApp, "refresh_ports", lambda self: None)
        self.patch_log.start(); self.patch_ports.start()
        self.app = app_module.HostApp()
        self.app.withdraw()
        self.now = 1793066400.0
        self.app._wall_time = lambda: self.now
        self.app.dashboard._clock = lambda: self.now

    def tearDown(self):
        self.app.destroy()
        self.patch_ports.stop(); self.patch_log.stop()

    def status(self, bed, *, bv=0, br=0, be=0, bx=0):
        self.app._update_sleep_status(f"SLEEP P={bed} A=0 BED={bed} BV={bv} BR={br} SS={2 if bed else 0} BT=10 OT=10 BE={be} BX={bx} Bbin=12 Bamp=300")

    def test_reentry_preserves_whole_monitoring_record(self):
        self.status(1, be=1)
        first_path = self.app.night_recorder.csv_path
        self.now += 2; self.status(0, be=1, bx=1)
        self.now += 2; self.status(1, be=2, bx=1)
        self.assertEqual(self.app.night_recorder.csv_path, first_path)
        self.assertEqual(self.app.night_recorder.summary()["count"], 3)
        self.assertEqual(len(self.app.dashboard._history), 3)
        self.app._finish_night_recording()
        self.assertTrue(self.app._latest_night_report.is_file())
        self.assertEqual(self.app.night_recorder.summary()["algorithm_bed_entries"], 2)

    def test_range_does_not_create_fake_xy_and_valid_target_can_be_outside(self):
        self.status(0)
        self.assertIsNone(self.app.dashboard.target)
        self.app._handle_rx("control", b"TARGET V=1 X=95 Y=130 Z=0 N=8 SRC=MICRO\r\n")
        target = self.app.dashboard.target
        self.assertIsNotNone(target)
        self.assertFalse(self.app.dashboard.zone.contains(target))
        self.app._handle_rx("control", b"TARGET V=0\r\n")
        self.assertIsNone(self.app.dashboard.target)

    def test_stale_data_unknown_and_invalid_breath_not_displayed(self):
        self.status(1, bv=0, br=17)
        dashboard = self.app.dashboard
        dashboard.tick(connected=True, monitoring=True)
        self.assertEqual(dashboard.values["rate"].get(), "--")
        self.assertEqual(dashboard.values["bed"].get(), "在床")
        self.now += 11
        dashboard.tick(connected=True, monitoring=True)
        self.assertEqual(dashboard.values["bed"].get(), "未知")
        self.assertIn("中断", dashboard.values["quality"].get())

    def test_firmware_marker_captured_without_writing_to_device(self):
        with patch.object(self.app.control_serial, "send_command", side_effect=AssertionError("hardware write")):
            self.app._handle_rx("control", b"FW_VERIFY_VERSION=UART_POSITION_20261027_V3\r\n")
        self.assertEqual(self.app._firmware_marker, "UART_POSITION_20261027_V3")
        self.assertIn("20261027_V3", self.app.dashboard.values["firmware"].get())

    def test_empty_hif_does_not_erase_explicit_target(self):
        self.app.dashboard.set_target(parse_target_line("TARGET V=1 X=0 Y=100 Z=0 SRC=MICRO", self.now))
        self.app._handle_pointcloud_packet(SimpleNamespace(points=[]))
        self.assertIsNotNone(self.app.dashboard.target)
        self.assertEqual(self.app.dashboard.target.source, "MICRO")

    def test_old_connection_event_is_rejected(self):
        callback = self.app._receiver_callback("control")
        self.app._invalidate_inputs("control")
        callback(app_module.SerialEvent("rx", b"SLEEP P=1 A=0 BED=1 BV=0 BR=0\r\n"))
        self.app._drain_events()
        self.assertEqual(self.app.night_recorder.summary()["count"], 0)
        self.assertFalse(self.app._night_recording)

    def test_queued_final_status_does_not_restart_after_stop(self):
        self.status(1)
        self.app._set_monitoring_state_for_command("mmwc stop")
        self.now += 2
        self.status(1)
        self.assertFalse(self.app._night_recording)
        self.assertEqual(self.app.night_recorder.summary()["count"], 1)

    def test_failed_event_does_not_stop_drain_scheduling(self):
        callback = self.app._receiver_callback("control")
        callback(app_module.SerialEvent("rx", b"anything\r\n"))
        before = len(self.app.tk.call("after", "info"))
        with patch.object(self.app, "_handle_rx", side_effect=OSError("simulated disk failure")):
            self.app._drain_events()
        after = len(self.app.tk.call("after", "info"))
        self.assertGreater(after, before)
        self.assertIn("simulated disk failure", self.app._recording_error)


if __name__ == "__main__":
    unittest.main()
