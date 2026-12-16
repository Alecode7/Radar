"""Host worker to real P2 C runtime through memory UART; never opens COM."""
from pathlib import Path
import json
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_startup import Device, R
from rsp_protocol import IDS, decode, encode, SerialClient
import protocol_gui as gui


class RuntimePort:
    timeout = .05
    write_timeout = .5

    def __init__(self, panel, fail_diagnostic=False):
        self.panel = panel
        self.fail_diagnostic = fail_diagnostic
        self.device = Device()
        self.device.automatic_running()
        R.rt_line(b'SLEEP P=1 BED=1 A=0 BV=1 BR=20 SS=2', 4)
        R.rt_heart(-1, 0)  # Real bridge publishes reason 9: waiting confirmation.
        self.device.step()
        self.device.frames.clear()
        self.rx = bytearray()
        self.requests = []
        self.closed = False

    def write(self, data):
        request = decode(data)
        self.requests.append(request.id)
        if request.id == IDS['DIAGNOSTICS'] and self.fail_diagnostic:
            raise OSError('injected UART failure')
        R.rt_feed(data, len(data))
        self.device.step()
        if request.id == IDS['STOP']:
            self.device.ack(0, 0, frames=5)
        for frame in self.device.frames:
            self.rx.extend(encode(frame.kind, frame.id, frame.sequence, frame.body))
        self.device.frames.clear()
        if request.id == IDS['DIAGNOSTICS'] and IDS['STOP'] not in self.requests:
            self.panel.jobs.put(('STOP', None))
        if request.id == IDS['STATS']:
            self.panel.quit.set()
        return len(data)

    def read(self, n):
        data = bytes(self.rx[:n])
        del self.rx[:n]
        return data

    def close(self):
        self.closed = True


class GuiAutomaticDiagnosticsTests(unittest.TestCase):
    def panel(self):
        panel = gui.Panel.__new__(gui.Panel)
        panel.jobs = queue.Queue()
        panel.messages = queue.Queue()
        panel.quit = threading.Event()
        panel.config = None
        return panel

    def run_worker(self, fail_diagnostic=False):
        panel = self.panel()
        port = RuntimePort(panel, fail_diagnostic)
        ticks = [100.0]

        def advance(seconds):
            ticks[0] += 1
            if ticks[0] > 120:
                raise AssertionError('worker did not stop')

        clock = SimpleNamespace(monotonic=lambda: ticks[0], sleep=advance)
        with tempfile.TemporaryDirectory(prefix='p2_host_') as folder:
            with patch.object(gui, 'ROOT', Path(folder)), patch.object(gui, 'time', clock), \
                    patch.object(gui.serial, 'Serial', return_value=port) as serial_open:
                panel.run('MEMORY_ONLY')
            serial_open.assert_called_once_with('MEMORY_ONLY', 115200, timeout=.05, write_timeout=.5)
            rows = [json.loads(line) for file in (Path(folder)/'logs').glob('*.jsonl')
                    for line in file.read_text(encoding='utf-8').splitlines()]
        self.assertTrue(port.closed)
        self.assertEqual(R.rt_lock_errors(), 0)
        return panel, port, rows

    def test_automatic_reason_survives_stop_and_statistics_are_saved(self):
        panel, port, rows = self.run_worker()
        diagnostics = [row for row in rows if row['direction'] == 'DIAGNOSTIC']
        self.assertTrue(diagnostics)
        first = diagnostics[0]
        self.assertEqual(first['source'], 'automatic')
        self.assertTrue(first['reason_valid'])
        self.assertEqual((first['reason'], first['reason_text'], first['mode']), (9, '等待连续确认', 1))
        stopped = [row for row in rows if row['direction'] == 'STATS']
        self.assertEqual(len(stopped), 1)
        self.assertEqual(stopped[0]['source'], 'automatic_stopped')
        self.assertEqual((stopped[0]['monitoring'], stopped[0]['heart_count']), (0, 0))
        self.assertEqual(stopped[0]['monitor_id'], first['monitor_id'])
        # The pending STOP gets the very next transaction after diagnostics.
        index = port.requests.index(IDS['DIAGNOSTICS'])
        self.assertEqual(port.requests[index+1], IDS['STOP'])
        self.assertNotIn(IDS['START'], port.requests)
        self.assertFalse(any(row['direction'] == 'ERROR' for row in rows))
        self.assertEqual(rows[-1]['direction'], 'CLOSED')
        self.assertEqual(rows[-1]['parser_errors'], 0)

    def test_connection_failure_is_preserved_with_close_record(self):
        _, _, rows = self.run_worker(fail_diagnostic=True)
        errors = [row for row in rows if row['direction'] == 'ERROR']
        self.assertTrue(errors)
        self.assertIn('injected UART failure', errors[-1]['error'])
        self.assertEqual(rows[-1]['direction'], 'CLOSED')
        self.assertIn('injected UART failure', rows[-1]['reason'])

    def test_diagnostic_with_changed_boot_is_not_published(self):
        panel = self.panel()
        port = RuntimePort(panel)
        client = SerialClient(port)
        client.open_link()
        client.boot ^= 1
        rows = []
        with self.assertRaisesRegex(RuntimeError, '算法诊断启动身份变化'):
            panel.read_diagnostic(client, lambda *args, **kwargs: rows.append(kwargs), 'automatic')
        self.assertEqual(rows, [])
        self.assertTrue(panel.messages.empty())


if __name__ == '__main__':
    unittest.main()
