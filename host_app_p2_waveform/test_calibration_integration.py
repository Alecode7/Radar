"""Real Tk/RX pipeline with mocked devices; all evidence files are retained."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import app as app_module
from calibration_store import DIAG_COMMAND, GET_COMMAND, SAVE_COMMAND
from monitor_dashboard import MonitorDashboard
from serial_service import SerialEvent
from test_calibration_store import diag_lines, store_lines, PAIRS_LINE

EVIDENCE = Path("D:/REA/workspace/host-calibration-button-20261029/test-output")


class CalibrationIntegrationTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        self.output = Path(tempfile.mkdtemp(prefix=self._testMethodName + "-", dir=EVIDENCE))
        self.patchers = []

        def isolated_dashboard(master, **kwargs):
            kwargs["preferences_path"] = self.output / "preferences.json"
            return MonitorDashboard(master, **kwargs)

        self.patch(app_module, "LOG_DIR", self.output)
        self.patch(app_module.HostApp, "refresh_ports", return_value=None)
        self.patch(app_module, "MonitorDashboard", side_effect=isolated_dashboard)
        self.app = app_module.HostApp()
        self.app.withdraw()
        self.errors = []
        self.app.report_callback_exception = lambda *args: self.errors.append(args)
        self.send = self.patch(self.app.control_serial, "send_command", autospec=True)
        self.app.update_idletasks()
        self.addCleanup(self.cleanup)

    def patch(self, obj, name, *args, **kwargs):
        patcher = patch.object(obj, name, *args, **kwargs)
        self.patchers.append(patcher)
        return patcher.start()

    def cleanup(self):
        try:
            for timer in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.after_cancel(timer)
            self.app.destroy()
        finally:
            for patcher in reversed(self.patchers):
                patcher.stop()
        self.assertEqual(self.errors, [])

    def connect(self):
        conn = Mock(spec=["port", "close"])
        conn.port = "OFFLINE"
        self.app.control_serial.connection = conn
        self.app._update_connection_status()

    def receive(self, *lines):
        self.app._handle_rx("control", ("\r\n".join(lines) + "\r\n").encode("ascii"))
        self.app.update_idletasks()

    def ack(self, command, *lines):
        self.receive("psic:/$ " + command, *lines, "Command Success")

    def begin_save(self):
        self.connect()
        self.app.calibration_save_button.invoke()
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_disconnected_button_sends_nothing(self):
        self.assertTrue(self.app.calibration_save_button.instate(["disabled"]))
        self.app.calibration_save_button.invoke()
        self.assertFalse(self.app._begin_calibration_operation(save=True))
        self.send.assert_not_called()

    def test_existing_one_click_start_still_sends_original_sequence(self):
        self.connect()
        self.app._control_command_buttons[0].invoke()
        self.assertEqual(self.send.call_args_list, [
            call("mmwc stop"), call("mmwc report points 100"), call("mmwc start")])

    def test_normal_success_message_without_echo_does_not_send_next_step(self):
        self.begin_save()
        self.receive("Command Success")
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_queued_next_step_is_cancelled_on_disconnect(self):
        self.begin_save()
        self.app._handle_rx("control", b"psic:/$ mmwc stop\r\nCommand Success\r\n")
        self.app._invalidate_inputs("control")
        self.app.update_idletasks()
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_real_button_runs_acknowledged_save_and_verification(self):
        self.begin_save()
        self.app.calibration_save_button.invoke()
        self.assertEqual(len(self.send.call_args_list), 1)
        self.ack("mmwc stop")
        self.assertEqual(self.send.call_args_list[-1], call(SAVE_COMMAND))
        self.ack(SAVE_COMMAND, *store_lines())
        self.assertEqual(self.send.call_args_list[-1], call(DIAG_COMMAND))
        self.ack(DIAG_COMMAND, *diag_lines())
        self.assertEqual(self.send.call_args_list[-1], call(GET_COMMAND))
        self.ack(GET_COMMAND, PAIRS_LINE)
        self.assertIsNone(self.app._calibration_flow)
        self.assertIn("已保存并读回一致", self.app.calibration_status_var.get())
        self.assertFalse(self.app.calibration_save_button.instate(["disabled"]))
        self.assertNotIn(call("mmwc start"), self.send.call_args_list)

    def test_read_button_never_sends_stop_save_or_restore(self):
        self.connect()
        self.app.calibration_verify_button.invoke()
        self.ack(DIAG_COMMAND, *diag_lines())
        self.ack(GET_COMMAND, PAIRS_LINE)
        self.assertEqual(self.send.call_args_list, [call(DIAG_COMMAND), call(GET_COMMAND)])
        self.assertIn("Flash与当前参数一致", self.app.calibration_status_var.get())

    def test_generic_and_mount_commands_blocked_during_save(self):
        self.begin_save()
        self.app.send_command("mmwc start")
        self.assertFalse(self.app._begin_mount_transaction("get"))
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_manual_command_is_retained_while_save_is_busy(self):
        self.begin_save()
        self.app.command_entry.insert(0, "mmwc start")
        self.app.send_manual_command()
        self.assertEqual(self.app.command_entry.get(), "mmwc start")
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_mount_transaction_blocks_new_save(self):
        self.connect()
        self.app._mount_pending = {"id": 7}
        self.assertFalse(self.app._begin_calibration_operation(save=True))
        self.send.assert_not_called()

    def test_known_v5_requires_v6_without_sending(self):
        self.connect()
        self.app._firmware_marker = "UART_CALIB_DIAG_20261028_V5"
        self.assertFalse(self.app._begin_calibration_operation(save=True))
        self.send.assert_not_called()
        self.assertIn("V6", self.app.calibration_status_var.get())

    def test_send_failure_does_not_continue(self):
        self.connect()
        self.send.side_effect = RuntimeError("offline write failure")
        self.app.calibration_save_button.invoke()
        self.assertIsNone(self.app._calibration_flow)
        self.assertEqual(len(self.send.call_args_list), 1)
        self.assertIn("发送失败", self.app.calibration_status_var.get())

    def test_timeout_has_no_automatic_retry(self):
        self.begin_save()
        flow = self.app._calibration_flow
        self.app._calibration_timeout(flow, "mmwc stop")
        self.assertIsNone(self.app._calibration_flow)
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_disconnect_aborts_and_stale_ack_cannot_send_save(self):
        self.begin_save()
        self.app._invalidate_inputs("control")
        self.ack("mmwc stop")
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])
        self.assertIsNone(self.app._calibration_flow)

    def test_reboot_aborts_before_another_write(self):
        self.begin_save()
        self.receive("FW_VERIFY_VERSION=UART_CALIB_STORE_20261029_V6")
        self.ack("mmwc stop")
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])
        self.assertIsNone(self.app._calibration_flow)

    def test_firmware_error_prevents_query_and_success_message(self):
        self.begin_save()
        self.ack("mmwc stop")
        self.ack(SAVE_COMMAND, "CALIB_STORE ERROR=READBACK_VERIFY LEN=20")
        self.assertIsNone(self.app._calibration_flow)
        self.assertNotIn(call(DIAG_COMMAND), self.send.call_args_list)
        self.assertNotIn("已保存并读回一致", self.app.calibration_status_var.get())

    def test_serial_error_aborts(self):
        self.begin_save()
        generation = self.app._input_generation["control"]
        self.app.event_queue.put(("control", generation, SerialEvent("error", "offline error")))
        self.app._drain_events()
        self.assertIsNone(self.app._calibration_flow)
        self.assertEqual(self.send.call_args_list, [call("mmwc stop")])

    def test_fragmented_rx_ack_and_payloads(self):
        self.connect()
        self.app._begin_calibration_operation(save=False)
        data = ("psic:/$ " + DIAG_COMMAND + "\r\n" + "\r\n".join(diag_lines()) + "\r\nCommand Success\r\n").encode("ascii")
        for offset in range(0, len(data), 7):
            self.app._handle_rx("control", data[offset:offset + 7])
        self.app.update_idletasks()
        self.assertEqual(self.send.call_args_list, [call(DIAG_COMMAND), call(GET_COMMAND)])
        self.ack(GET_COMMAND, PAIRS_LINE)
        self.assertIsNone(self.app._calibration_flow)


if __name__ == "__main__":
    unittest.main()
