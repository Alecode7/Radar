from pathlib import Path
import sys
import uuid
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serial_service
import p2_waveform_app as ui
from test_p2_bridge import wrapped, iq, heart


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(__file__).resolve().parents[1]/'verification/test-runs'/uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.patches = [patch.object(ui.legacy, 'LOG_DIR', self.folder),
            patch.object(serial_service.serial, 'Serial', side_effect=AssertionError('Real COM forbidden')),
            patch.object(serial_service.list_ports, 'comports', return_value=[])]
        for item in self.patches:
            item.start()
        self.window = ui.W803WaveformApp()
        self.window.withdraw()
        self.commands = []
        self.window.control_serial.connection = SimpleNamespace(port='MEMORY',
            write=lambda data: self.commands.append(data) or len(data), close=lambda: None)

    def tearDown(self):
        self.window.destroy()
        for item in reversed(self.patches):
            item.stop()

    def feed(self, text, size=13):
        data = (text+'\r\n').encode('ascii')
        for index in range(0, len(data), size):
            self.window._handle_rx('control', data[index:index+size])

    def status(self):
        self.feed(wrapped('SLEEP P=1 BED=1 A=0 BV=1 BR=18 SS=2'))

    def test_fragmented_iq_drives_existing_waveform_and_never_pc_hr(self):
        w = self.window
        with patch.object(w.heart_rate_estimator, 'add_line', side_effect=AssertionError('No PC HR')), \
             patch.object(w.heart_rate_estimator, 'maybe_estimate', side_effect=AssertionError('No PC HR')):
            self.status()
            self.feed(iq(),1)
            self.feed(iq(n=2,ms=1200),7)
            self.assertEqual(len(w.phase_waveform.points),2)
            self.assertEqual(w.phase_waveform.points[-1].real,200)
            w._draw_phase_waveform()
            self.assertTrue(w.phase_waveform_canvas.find_all())
            self.assertEqual(self.commands,[])

    def test_accepted_device_hr_is_displayed_and_rejected_result_clears_it(self):
        w = self.window
        self.status()
        self.feed(iq())
        self.status()
        self.feed(heart())
        self.assertIn('65',w.status_vars['heart_rate'].get())
        self.assertEqual(w._session_heart_values,[65])
        self.feed(heart(GROUP=2,CORE_BPM=-1,REASON=7,CORE_FRESH=0,CONF_MS=0xffffffff,AGE_MS=0xffffffff))
        self.assertNotIn('65',w.status_vars['heart_rate'].get())
        self.assertIn('频谱峰值不足',w.status_vars['heart_rate'].get())
        self.assertEqual(w._session_heart_values,[65])

    def test_command_mapping_and_stop_do_not_restart_on_tail_data(self):
        w = self.window
        w.send_command('link start\nlink trace on')
        self.assertEqual(self.commands,[b'link start\r\n',b'link trace on\r\n'])
        self.status()
        self.feed(iq())
        w.send_command('link stop')
        before=len(w.phase_waveform.points)
        self.status()
        self.feed(iq(n=2,ms=1200))
        self.assertFalse(w._monitoring_active)
        self.assertEqual(len(w.phase_waveform.points),before)

    def test_old_commands_and_calibration_are_blocked(self):
        w = self.window
        with patch.object(ui.messagebox,'showwarning'):
            w.send_command('mmwc start')
        self.assertFalse(w._begin_calibration_operation(save=True))
        self.assertFalse(w._begin_mount_transaction('get'))
        with self.assertRaises(ValueError):
            w.control_serial.send_command('sleepcfg save')
        self.assertEqual(self.commands,[])

    def test_connection_callback_automatically_enables_trace_but_does_not_start(self):
        w = self.window
        w.control_serial.connection=None
        def connect(_):
            w.control_serial.connection=SimpleNamespace(port='MEMORY',
                write=lambda data:self.commands.append(data) or len(data), close=lambda:None)
        with patch.object(ui.legacy.HostApp,'toggle_device_connection',connect):
            w.toggle_device_connection()
        self.assertEqual(self.commands,[b'link status\r\n',b'link trace on\r\n'])

    def test_split_binary_protocol_signature_identifies_wrong_port(self):
        w = self.window
        for byte in b'RS\x01\x01':
            w._handle_rx('control',bytes([byte]))
        self.assertTrue(w._p2_wrong_port)
        self.assertIn('六针协议口',w.phase_summary_var.get())

    def test_fresh_sleep_status_recovers_from_prestart_stopped_state(self):
        w = self.window
        self.feed('W803_LINK: RXSTATE EPOCH=6 STATE=3')
        w.send_command('link start')
        self.status()
        self.assertTrue(w._monitoring_active)

    def test_epoch_reset_clears_sleep_context_and_heart_overlay(self):
        w = self.window
        self.feed(iq())
        self.status()
        self.feed(heart())
        self.assertEqual(w._latest_heart_rate,65)
        self.feed(iq(n=1,ms=20,gen=2))
        self.assertIsNone(w._latest_sleep_status)
        self.assertEqual(w._latest_heart_rate,0)


if __name__=='__main__':
    unittest.main()
