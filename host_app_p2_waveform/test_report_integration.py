"""Real Tk report actions, isolated data, mocked serial and browser launch."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import app as app_module
from monitor_dashboard import MonitorDashboard
from overnight_recorder import OvernightRecorder
from parsers import SleepStatus

EVIDENCE = Path('D:/REA/workspace/sleep-report-upgrade-20261029/test-output')


class ReportIntegrationTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        self.output = Path(tempfile.mkdtemp(prefix=self._testMethodName + '-', dir=EVIDENCE))
        self.patchers = []

        def dashboard(master, **kwargs):
            kwargs['preferences_path'] = self.output / 'preferences.json'
            return MonitorDashboard(master, **kwargs)

        self.patch(app_module, 'LOG_DIR', self.output)
        self.patch(app_module.HostApp, 'refresh_ports', return_value=None)
        self.patch(app_module, 'MonitorDashboard', side_effect=dashboard)
        self.opened = self.patch(app_module.os, 'startfile')
        for name in ('showinfo', 'showwarning', 'showerror'):
            self.patch(app_module.messagebox, name, return_value=None)

        class InlineThread:
            def __init__(self, *, target, **kwargs):
                self.target = target
            def start(self):
                self.target()

        self.threads = self.patch(app_module.threading, 'Thread', side_effect=InlineThread)
        self.app = app_module.HostApp()
        self.app.withdraw()
        self.errors = []
        self.app.report_callback_exception = lambda *args: self.errors.append(args)
        self.send = self.patch(self.app.control_serial, 'send_command', autospec=True)
        self.app.update_idletasks()
        self.addCleanup(self.cleanup)

    def patch(self, obj, name, *args, **kwargs):
        patcher = patch.object(obj, name, *args, **kwargs)
        result = patcher.start()
        self.patchers.append(patcher)
        return result

    def cleanup(self):
        try:
            for timer in self.app.tk.splitlist(self.app.tk.call('after', 'info')):
                self.app.after_cancel(timer)
            self.app.destroy()
        finally:
            for patcher in reversed(self.patchers):
                patcher.stop()
        self.assertEqual(self.errors, [])

    def status(self):
        return SleepStatus(True, False, True, True, 18, sleep_state=2)

    def fixture(self):
        recorder = OvernightRecorder(self.output)
        recorder.start({'expected_interval_s': 2}, 1793265429)
        recorder.add_status(self.status(), 1793265429)
        recorder.add_status(self.status(), 1793265431)
        recorder.finish(1793265431)
        return recorder.csv_path

    def test_open_report_generates_html_and_uses_no_device(self):
        path = self.fixture()
        self.app._open_night_report()
        self.app._poll_monitoring_reports()
        html = path.with_name(path.stem + '_report.html')
        self.assertTrue(html.is_file())
        self.opened.assert_called_once_with(str(html))
        self.send.assert_not_called()

    def test_stop_generates_html_automatically_without_opening_browser(self):
        self.app._wall_time = lambda: 1793265431
        self.app._start_night_recording(1793265429)
        path = self.app.night_recorder.csv_path
        self.app.night_recorder.add_status(self.status(), 1793265429)
        self.app.night_recorder.add_status(self.status(), 1793265431)
        self.app._finish_night_recording()
        self.app._poll_monitoring_reports()
        self.assertTrue(path.with_name(path.stem + '_report.html').exists())
        self.assertTrue(path.with_name(path.stem + '_report.txt').exists())
        self.opened.assert_not_called()

    def test_running_preview_does_not_stop_or_finish_recording(self):
        self.app._wall_time = lambda: 1793265431
        self.app._start_night_recording(1793265429)
        self.app.night_recorder.add_status(self.status(), 1793265429)
        self.app.night_recorder.add_status(self.status(), 1793265431)
        self.app._open_night_report()
        self.app._poll_monitoring_reports()
        self.assertTrue(self.app._night_recording)
        self.assertIn('_preview.html', self.opened.call_args.args[0])
        self.send.assert_not_called()

    def test_repeated_open_during_generation_reuses_job(self):
        path = self.fixture()
        self.app._queue_monitoring_report(path, open_when_ready=False)
        self.app._queue_monitoring_report(path, open_when_ready=True)
        self.assertEqual(self.threads.call_count, 1)
        self.app._poll_monitoring_reports()
        self.opened.assert_called_once()

    def test_bad_source_never_opens_an_old_report(self):
        self.fixture()
        path = self.output / 'bad.csv'
        path.write_text('x,y\n1,2\n', encoding='utf-8')
        self.app._queue_monitoring_report(path, open_when_ready=True)
        self.app._poll_monitoring_reports()
        self.opened.assert_not_called()
        app_module.messagebox.showerror.assert_called_once()

    def test_generation_error_does_not_erase_recording(self):
        path = self.fixture()
        before = path.read_bytes()
        with patch.object(app_module, 'write_monitoring_report', side_effect=OSError('offline error')):
            self.app._queue_monitoring_report(path, open_when_ready=True)
        self.app._poll_monitoring_reports()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.app._recording_error, '')
        self.opened.assert_not_called()

    def test_empty_folder_is_explained_without_connecting(self):
        self.app._open_night_report()
        app_module.messagebox.showinfo.assert_called_once()
        self.send.assert_not_called()
        self.opened.assert_not_called()

    def test_close_path_finishes_html_without_worker(self):
        self.app._wall_time = lambda: 1793265431
        self.app._start_night_recording(1793265429)
        self.app.night_recorder.add_status(self.status(), 1793265429)
        self.app.night_recorder.add_status(self.status(), 1793265431)
        path = self.app.night_recorder.csv_path
        self.app._report_closed = True
        self.app._finish_night_recording()
        self.assertTrue(path.with_name(path.stem + '_report.html').exists())
        self.threads.assert_not_called()

    def test_thread_start_failure_is_reported_without_changing_monitoring(self):
        path = self.fixture()
        self.threads.side_effect = RuntimeError('thread unavailable')
        self.app._queue_monitoring_report(path, open_when_ready=True)
        self.assertFalse(self.app._report_jobs)
        self.opened.assert_not_called()
        app_module.messagebox.showerror.assert_called_once()


if __name__ == '__main__':
    unittest.main()
