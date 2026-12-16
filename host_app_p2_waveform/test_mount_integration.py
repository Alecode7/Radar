"""Real Tk mount-configuration integration, with no serial hardware or cleanup.

Each test retains its preferences and any logs below EVIDENCE. Run alongside
the other host tests with ``python -m unittest test_mount_integration -v``.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

if __package__:
    from . import app as app_module
    from .monitor_dashboard import MonitorDashboard
    from .parsers import Point
else:
    import app as app_module
    from monitor_dashboard import MonitorDashboard
    from parsers import Point


EVIDENCE = Path("D:/REA/workspace/height-config-20261027-v4/test-output")
SETTINGS = {"height_above_bed_m": "0.60", "pitch_deg": "20", "bin_size_cm": "8"}
ACK = (
    "SLEEPCFG ID={request_id} RET=0 ENABLED=1 HEIGHT_CM=60 PITCH_DEG=20 "
    "FRAME=BED XMIN=-50 XMAX=50 YMIN=50 YMAX=180 ZMIN=-70 ZMAX=70"
)
RAW_ACK = (
    "SLEEPCFG ID={request_id} RET=0 ENABLED=0 HEIGHT_CM=0 PITCH_DEG=0 "
    "FRAME=RADAR XMIN=-50 XMAX=50 YMIN=50 YMAX=180 ZMIN=-70 ZMAX=70"
)


class MountIntegrationTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        self.output = Path(tempfile.mkdtemp(prefix=self._testMethodName + "-", dir=EVIDENCE))
        self.preferences_path = self.output / "monitor_preferences.json"
        self.callback_errors = []

        def dashboard_in_output(master, **kwargs):
            # Keep the real widget and all its callbacks; isolate only its file.
            kwargs["preferences_path"] = self.preferences_path
            return MonitorDashboard(master, **kwargs)

        self._patch(app_module, "LOG_DIR", self.output)
        self._patch(app_module.HostApp, "refresh_ports", return_value=None)
        self._patch(app_module, "MonitorDashboard", side_effect=dashboard_in_output)
        # Never leave a modal dialog waiting for a person during offline tests.
        for name in ("showinfo", "showwarning", "showerror"):
            self._patch(app_module.messagebox, name, return_value=None)

        self.app = app_module.HostApp()
        self.addCleanup(self._destroy_app)
        self.app.withdraw()
        self.app.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.dashboard = self.app.dashboard
        self.now = 1793066400.0
        self.app._wall_time = lambda: self.now
        self.dashboard._clock = lambda: self.now
        self.send = self._patch(self.app.control_serial, "send_command", autospec=True)
        self.connection = None
        self.app.update_idletasks()

    def _patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def _destroy_app(self):
        # Tk's after scripts outlive destroyed widgets in a shared interpreter.
        # Cancel this root's timers so later tests cannot run orphan callbacks.
        try:
            for timer in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.after_cancel(timer)
        finally:
            self.app.destroy()  # Exercise the actual SerialService.disconnect.
        if self.connection is not None:
            self.connection.close.assert_called_once_with()
        self.assertEqual(self.callback_errors, [], "unexpected Tk callback exception")

    def connect_fake(self):
        self.assertIsNone(self.app.control_serial.connection)
        self.connection = Mock(name="offline_control_connection", spec=["close"])
        self.app.control_serial.connection = self.connection

    def receive(self, line):
        self.app._handle_rx("control", (line + "\r\n").encode("ascii"))

    def assert_unconfirmed(self):
        self.assertIsNone(self.app._device_mount)
        self.assertIsNone(self.dashboard.mount_config)

    def begin_apply(self):
        if self.app.control_serial.connection is None:
            self.connect_fake()
        self.assertTrue(self.dashboard.save_installation_settings(SETTINGS, apply=True))
        pending = self.app._mount_pending
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "mount")
        self.assertEqual((pending["height"], pending["pitch"]), (60, 20))
        self.assertTrue(self.dashboard._mount_pending)
        request_id = pending["id"]
        self.assertEqual(self.send.call_args_list[-2:], [
            call("mmwc stop"), call(f"sleepcfg mount 60 20 {request_id}")])
        return request_id

    def confirm_mount(self):
        request_id = self.begin_apply()
        self.receive(ACK.format(request_id=request_id))
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        config = self.app._device_mount
        self.assertIsNotNone(config)
        self.assertTrue(config.enabled)
        self.assertEqual((config.height_cm, config.pitch_deg, config.frame), (60, 20, "BED"))
        self.assertIs(self.dashboard.mount_config, config)
        return request_id

    def test_save_only_persists_direct_height_and_fresh_dashboard_loads_it(self):
        self.assertIsInstance(self.dashboard, MonitorDashboard)
        self.assertEqual(self.dashboard.preferences_path, self.preferences_path)
        self.assertTrue(self.dashboard.save_installation_settings(SETTINGS, apply=False))
        self.send.assert_not_called()
        self.assert_unconfirmed()
        self.assertIsNone(self.app._mount_pending)
        saved = json.loads(self.preferences_path.read_text(encoding="utf-8"))
        for key, value in SETTINGS.items():
            self.assertEqual(saved[key], value)
        self.assertEqual(self.app._installation_info["height_above_bed_m"], "0.60")
        self.assertIn("0.60", self.dashboard.values["install"].get())

        fresh = MonitorDashboard(self.app, preferences_path=self.preferences_path)
        try:
            for key, value in SETTINGS.items():
                self.assertEqual(fresh._settings[key], value)
            self.assertIn("0.60", fresh.values["install"].get())
            self.assertIn("尚未", fresh.values["applied"].get())
            self.assertIsNone(fresh.mount_config)
            self.assertFalse(fresh._mount_pending)
        finally:
            fresh.destroy()
        self.send.assert_not_called()

    def test_save_only_while_connected_never_sends_or_confirms(self):
        self.connect_fake()
        self.assertTrue(self.dashboard.save_installation_settings(SETTINGS, apply=False))
        self.send.assert_not_called()
        self.assert_unconfirmed()
        self.assertIsNone(self.app._mount_pending)

    def test_apply_waits_for_exact_ack_and_ignores_different_request_id(self):
        request_id = self.begin_apply()
        self.assertEqual(self.send.call_args_list, [
            call("mmwc stop"), call(f"sleepcfg mount 60 20 {request_id}")])
        self.assert_unconfirmed()
        self.assertIn("尚未", self.dashboard.values["applied"].get())
        pending = self.app._mount_pending
        self.receive(ACK.format(request_id=request_id + 1))
        self.assertIs(self.app._mount_pending, pending)
        self.assertTrue(self.dashboard._mount_pending)
        self.assert_unconfirmed()

        self.receive(ACK.format(request_id=request_id))
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        config = self.app._device_mount
        self.assertIsNotNone(config)
        self.assertTrue(config.enabled)
        self.assertEqual((config.height_cm, config.pitch_deg, config.frame), (60, 20, "BED"))
        self.assertIs(self.dashboard.mount_config, config)
        zone = self.dashboard.zone
        self.assertEqual((zone.x_min, zone.x_max, zone.y_min, zone.y_max, zone.z_min, zone.z_max),
                         (-50, 50, 50, 180, -70, 70))
        self.assertIn("已确认", self.dashboard.values["applied"].get())
        self.assertEqual(self.send.call_count, 2, "receiving ACKs must not write commands")

    def test_matching_id_with_wrong_mount_values_does_not_confirm(self):
        for old, new in (("HEIGHT_CM=60", "HEIGHT_CM=61"),
                         ("PITCH_DEG=20", "PITCH_DEG=21"),
                         ("ENABLED=1", "ENABLED=0")):
            with self.subTest(mismatch=new):
                request_id = self.begin_apply()
                response = ACK.format(request_id=request_id).replace(old, new)
                if old == "ENABLED=1":
                    response = response.replace("FRAME=BED", "FRAME=RADAR")
                self.receive(response)
                self.assert_unconfirmed()
                self.assertNotIn("雷达已确认", self.dashboard.values["applied"].get())
                # A malformed response may remain pending until timeout; either
                # way it must never become confirmation of this request.
                self.app._mount_transaction_timeout(request_id)

    def test_confirmed_mount_transforms_real_point_to_bed_plane_in_side_view(self):
        self.confirm_mount()
        self.app._monitoring_active = True
        self.dashboard.tick(connected=True, monitoring=True)
        self.dashboard.view_var.set("侧视 Y/Z")
        # Independent inverse rotation of bed point (12, 100, 0), with the
        # sensor 60 cm above bed and pitched downward by 20 degrees.
        angle = math.radians(20)
        raw_y = 100 * math.cos(angle) + 60 * math.sin(angle)
        raw_z = 100 * math.sin(angle) - 60 * math.cos(angle)
        point = Point(kind="motion", x_cm=12, y_cm=raw_y, z_cm=raw_z, snr_db=20)
        self.app._handle_pointcloud_packet(SimpleNamespace(points=[point], frame_index=1))
        raw = self.dashboard.target
        self.assertIsNotNone(raw)
        self.assertAlmostEqual(raw.y_cm, raw_y)
        self.assertAlmostEqual(raw.z_cm, raw_z)
        bed = self.dashboard.mount_config.transform_position(raw)
        self.assertAlmostEqual(bed.x_cm, 12)
        self.assertAlmostEqual(bed.y_cm, 100)
        self.assertAlmostEqual(bed.z_cm, 0)
        self.assertTrue(self.dashboard.zone.contains(bed))
        self.dashboard.draw_position()
        label = self.dashboard.values["position"].get()
        self.assertIn("X +0.12m", label)
        self.assertIn("Y 1.00m", label)
        self.assertRegex(label, r"Z [+-]0\.00m")
        self.assertIn("框内", label)
        canvas = self.dashboard.position_canvas
        references = canvas.find_withtag("bed_reference")
        self.assertEqual(len(references), 2)
        bedline = next(item for item in references if canvas.type(item) == "line")
        text = next(item for item in references if canvas.type(item) == "text")
        self.assertEqual(canvas.itemcget(text, "text"), "床面 Z=0")
        line_coords = canvas.coords(bedline)
        self.assertAlmostEqual(line_coords[1], line_coords[3])
        # The last two ovals are the target ring and its center; both must
        # actually render at bed height, rather than only changing the label.
        ovals = [item for item in canvas.find_all() if canvas.type(item) == "oval"]
        self.assertEqual(len(ovals), 3)
        for item in ovals[-2:]:
            coords = canvas.coords(item)
            self.assertAlmostEqual((coords[1] + coords[3]) / 2, line_coords[1])

    def test_get_reads_config_without_stopping_active_monitoring(self):
        self.connect_fake()
        self.app._set_monitoring_state_for_command("mmwc start")
        self.assertTrue(self.app._monitoring_active)
        self.assertTrue(self.app._night_recording)
        csv_path = self.app.night_recorder.csv_path
        with patch.object(self.app, "_finish_night_recording", wraps=self.app._finish_night_recording) as finish:
            self.assertTrue(self.dashboard.actions["query_mount"]())
            request_id = self.app._mount_pending["id"]
            self.assertEqual(self.send.call_args_list, [call(f"sleepcfg get {request_id}")])
            self.receive(ACK.format(request_id=request_id))
            finish.assert_not_called()
        self.assertTrue(self.app._monitoring_active)
        self.assertTrue(self.app._night_recording)
        self.assertEqual(self.app.night_recorder.csv_path, csv_path)
        self.assertIs(self.dashboard.mount_config, self.app._device_mount)
        self.assertTrue(self.dashboard.mount_config.enabled)

    def test_off_requires_disabled_ack_and_restores_raw_display(self):
        self.confirm_mount()
        self.send.reset_mock()
        self.assertTrue(self.dashboard.actions["disable_mount"]())
        request_id = self.app._mount_pending["id"]
        self.assertEqual(self.send.call_args_list, [
            call("mmwc stop"), call(f"sleepcfg off {request_id}")])
        self.assertTrue(self.dashboard.mount_config.enabled, "off must wait for its ACK")
        self.receive(RAW_ACK.format(request_id=request_id))
        config = self.app._device_mount
        self.assertIsNotNone(config)
        self.assertFalse(config.enabled)
        self.assertEqual(config.frame, "RADAR")
        self.assertIs(self.dashboard.mount_config, config)
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        self.dashboard.tick(connected=True, monitoring=True)
        self.dashboard.view_var.set("侧视 Y/Z")
        self.receive("TARGET V=1 X=12 Y=100 Z=-20 N=1 SRC=MICRO")
        self.assertEqual(self.dashboard.position_canvas.find_withtag("bed_reference"), ())
        self.assertIn("Y 1.00m", self.dashboard.values["position"].get())
        self.assertIn("Z -0.20m", self.dashboard.values["position"].get())
        self.assertIn("未启用", self.dashboard.values["applied"].get())

    def test_off_ack_still_enabled_cannot_confirm_raw_mode(self):
        self.confirm_mount()
        self.assertTrue(self.dashboard.actions["disable_mount"]())
        request_id = self.app._mount_pending["id"]
        self.receive(ACK.format(request_id=request_id))
        self.assert_unconfirmed()
        self.assertIn("未确认", self.dashboard.values["applied"].get())

    def test_timeout_invalidates_previous_confirmation_and_rejects_late_ack(self):
        self.confirm_mount()
        self.assertTrue(self.dashboard.actions["query_mount"]())
        request_id = self.app._mount_pending["id"]
        self.app._mount_transaction_timeout(request_id + 1)
        self.assertIsNotNone(self.app._mount_pending)
        self.assertIsNotNone(self.dashboard.mount_config)
        self.app._mount_transaction_timeout(request_id)
        self.assert_unconfirmed()
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        self.assertIn("未收到", self.dashboard.values["applied"].get())
        self.receive(ACK.format(request_id=request_id))
        self.assert_unconfirmed()

    def test_disconnect_invalidates_confirmation_and_pending_request(self):
        self.confirm_mount()
        self.assertTrue(self.dashboard.actions["query_mount"]())
        request_id = self.app._mount_pending["id"]
        self.send.reset_mock()
        self.app.toggle_device_connection()
        self.connection.close.assert_called_once_with()
        self.assertIsNone(self.app.control_serial.connection)
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        self.assert_unconfirmed()
        self.receive(ACK.format(request_id=request_id))
        self.assert_unconfirmed()
        self.send.assert_not_called()

    def test_firmware_boot_invalidates_confirmation_and_pending_request(self):
        self.confirm_mount()
        self.assertTrue(self.dashboard.actions["query_mount"]())
        request_id = self.app._mount_pending["id"]
        self.send.reset_mock()
        self.receive("FW_VERIFY_VERSION=UART_POSITION_20261027_V4")
        self.assertEqual(self.app._firmware_marker, "UART_POSITION_20261027_V4")
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        self.assert_unconfirmed()
        self.assertIn("启动", self.dashboard.values["applied"].get())
        self.receive(ACK.format(request_id=request_id))
        self.assert_unconfirmed()
        self.send.assert_not_called()

    def test_invalid_height_or_pitch_never_changes_preferences_or_sends(self):
        self.connect_fake()
        self.dashboard.save_installation_settings(SETTINGS, apply=False)
        original_bytes = self.preferences_path.read_bytes()
        original_settings = dict(self.dashboard._settings)
        original_info = dict(self.app._installation_info)
        for key, value in (("height_above_bed_m", "-0.01"),
                           ("height_above_bed_m", "NaN"),
                           ("height_above_bed_m", "Infinity"),
                           ("height_above_bed_m", "3.01"),
                           ("pitch_deg", "-1"), ("pitch_deg", "81"),
                           ("pitch_deg", "NaN")):
            for apply in (False, True):
                with self.subTest(field=key, value=value, apply=apply):
                    with self.assertRaises(ValueError):
                        self.dashboard.save_installation_settings({**SETTINGS, key: value}, apply=apply)
                    self.assertEqual(self.preferences_path.read_bytes(), original_bytes)
                    self.assertEqual(self.dashboard._settings, original_settings)
                    self.assertEqual(self.app._installation_info, original_info)
                    self.assertIsNone(self.app._mount_pending)
                    self.assert_unconfirmed()
                    self.send.assert_not_called()

    def test_offline_apply_get_and_off_never_write_commands(self):
        self.assertIsNone(self.app.control_serial.connection)
        for action in (
            lambda: self.dashboard.save_installation_settings(SETTINGS, apply=True),
            self.dashboard.actions["query_mount"],
            self.dashboard.actions["disable_mount"],
        ):
            with self.subTest(action=action):
                self.assertFalse(action())
                self.assertIsNone(self.app._mount_pending)
                self.assertFalse(self.dashboard._mount_pending)
                self.assert_unconfirmed()
                self.send.assert_not_called()

    def test_v3_without_ack_times_out_as_unsupported_without_false_application(self):
        self.connect_fake()
        self.receive("FW_VERIFY_VERSION=UART_POSITION_20261027_V3")
        with patch.object(self.app, "after", wraps=self.app.after) as after:
            request_id = self.begin_apply()
        self.assert_unconfirmed()
        # Invoke the real callback registered by the UI, without a 5 s sleep.
        timeouts = [entry.args[1] for entry in after.call_args_list
                    if entry.args and entry.args[0] == 5000]
        self.assertEqual(len(timeouts), 1)
        timeouts[0]()
        self.assert_unconfirmed()
        self.assertIsNone(self.app._mount_pending)
        self.assertFalse(self.dashboard._mount_pending)
        message = self.dashboard.values["applied"].get()
        self.assertIn("V4", message)
        self.assertIn("未收到", message)
        self.assertNotIn("雷达已确认", message)
        self.receive(ACK.format(request_id=request_id))
        self.assert_unconfirmed()
        self.assertEqual(self.send.call_count, 2)


    def test_busy_device_is_retried_without_resending_stop(self):
        self.connect_fake()
        request_id = self.begin_apply()
        busy = ACK.format(request_id=request_id).replace("RET=0", "RET=-2")
        self.receive(busy)
        self.assertIsNotNone(self.app._mount_pending)
        self.assertIsNone(self.app._device_mount)
        self.app._retry_mount_transaction(request_id)
        self.assertEqual(self.send.call_count, 3)
        commands = [item.args[0] for item in self.send.call_args_list]
        self.assertEqual(commands.count("mmwc stop"), 1)
        self.assertEqual(commands[-1], f"sleepcfg mount 60 20 {request_id}")
        self.receive(ACK.format(request_id=request_id))
        self.assertIsNotNone(self.app._device_mount)


if __name__ == "__main__":
    unittest.main()
