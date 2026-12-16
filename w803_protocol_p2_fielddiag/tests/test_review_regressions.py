"""Review regressions against the production service and memory serial only."""
import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_protocol import Server, D
from test_python_client import MemoryPort
import rsp_protocol as wire


def stats(server):
    code, data = server.request('STATS')
    assert code == 0
    return data


def events(server, rule):
    after = 0
    found = []
    while True:
        code, data = server.request('EVENTS', struct.pack('<I', after))
        assert code == 0
        count = struct.unpack_from('<I', data, 28)[0]
        if not count:
            return [event for event in found if event['rule'] == rule]
        page = [wire.event_decode(data[32+i*32:64+i*32]) for i in range(count)]
        found.extend(page)
        after = page[-1]['sequence']


class LifecycleRegressions(unittest.TestCase):
    def active_heart(self):
        s = Server(); s.open()
        s.set_config(hr_low=600, confirm_ms=1000, recover_ms=1000)
        s.start(); s.sleep(); s.heart(50); s.tick(0)
        s.tick(1100); s.sleep(); s.heart(50); s.tick(1100)
        self.assertTrue(s.alerts()['active'] & 4)
        return s

    def test_same_bed_gap_retains_alarm_until_new_normal_measurements(self):
        s = self.active_heart()
        s.tick(8000); s.tick(8100); s.sleep()
        self.assertTrue(s.alerts()['active'] & 4)
        self.assertTrue(s.alerts()['unknown'] & 4)
        self.assertNotIn(4, [e['transition'] for e in events(s, 2)])
        s.heart(70); s.tick(8100)
        self.assertTrue(s.alerts()['active'] & 4)
        s.tick(9200); s.sleep(); s.heart(70); s.tick(9200)
        self.assertFalse(s.alerts()['active'] & 4)
        self.assertEqual([e['transition'] for e in events(s, 2)], [1, 3, 5, 2])

    def test_gap_detected_by_sleep_without_intermediate_tick(self):
        s = self.active_heart(); s.now = 8100; s.sleep()
        self.assertTrue(s.alerts()['active'] & 4)
        self.assertTrue(s.alerts()['unknown'] & 4)

    def test_held_heart_from_before_gap_cannot_resume_normal_evidence(self):
        s=self.active_heart();s.tick(8100);s.sleep();s.heart(70,fresh=0,age=7000);s.tick(8100)
        self.assertTrue(s.alerts()['active']&4);self.assertTrue(s.alerts()['unknown']&4)
        self.assertIsNone(s.snapshot()['heart'])
        self.assertNotIn(5,[e['transition'] for e in events(s,2)])

    def test_real_bed_exit_generation_and_stop_end_alarm(self):
        for action in ('bed', 'generation', 'stop'):
            with self.subTest(action=action):
                s = self.active_heart(); s.tick(8000)
                if action == 'bed': s.sleep(bed=0)
                elif action == 'generation': D.p1_input_epoch(s.state, 99, s.now, 0)
                else: s.request('STOP')
                self.assertFalse(s.alerts()['active'] & 4)
                self.assertEqual(events(s, 2)[-1]['transition'], 4)

    def test_missing_measurement_alarm_cannot_recover_from_sleep_only(self):
        s = Server(); s.open(); s.set_config(missing_hr_ms=10000); s.start()
        for now in range(0, 11001, 1000): s.tick(now); s.sleep(); s.tick(now)
        self.assertTrue(s.alerts()['active'] & 32)
        s.tick(18000); s.sleep(); s.tick(18000)
        self.assertTrue(s.alerts()['active'] & 32)
        self.assertTrue(s.alerts()['unknown'] & 32)
        s.heart(70); s.tick(18000)
        self.assertFalse(s.alerts()['active'] & 32)
        self.assertEqual(events(s, 5)[-1]['transition'], 2)

    def test_stats_freeze_at_logical_stop_and_survive_all_later_queries(self):
        s = Server(); s.open(); s.tick(1000); s.start()
        s.tick(11000); s.request('STOP'); frozen = stats(s)
        s.now = 11500; s.actual_ack(0, running=0)
        self.assertEqual(stats(s), frozen)
        for now in range(16000, 76001, 5000):
            s.tick(now); D.p1_begin_control(s.state, 2, s.now); s.actual_ack(2, running=0)
            self.assertEqual(stats(s), frozen)
        s.tick(80000); s.start()
        self.assertEqual(struct.unpack_from('<I', stats(s), 8)[0], 2)
        self.assertEqual(struct.unpack_from('<II', stats(s), 12), (80000, 0))

    def test_source_reset_after_stop_does_not_move_end_time(self):
        s = Server(); s.open(); s.start(); s.tick(1000); s.request('STOP')
        frozen = stats(s)
        s.now = 1200; D.p1_source(s.state, 1, s.now)
        self.assertEqual(stats(s), frozen)

    def test_unsolicited_actual_stop_freezes_at_confirmed_observation(self):
        s = Server(); s.open(); s.tick(1000); s.start(); s.tick(5000)
        D.p1_begin_control(s.state, 2, s.now); s.actual_ack(2, running=0)
        self.assertEqual(struct.unpack_from('<II', stats(s), 16), (5000, 4000))

    def test_active_time_alarms_survive_gap_without_false_recovery(self):
        for index in (6, 7):
            with self.subTest(rule=index):
                s=Server();s.open();s.set_config(long_bed_ms=60000,away_ms=10000);s.start();s.sleep()
                end=62000 if index==6 else 12000
                for now in range(1000,end+1,1000):
                    s.tick(now);s.sleep(bed=int(index==6));s.tick(now)
                self.assertTrue(s.alerts()['active']&(1<<index))
                s.tick(end+7000);s.sleep(bed=int(index==6));s.tick(end+7000)
                self.assertTrue(s.alerts()['active']&(1<<index))
                self.assertTrue(s.alerts()['unknown']&(1<<index))
                self.assertNotIn(2,[e['transition'] for e in events(s,index)])


class ClientDeadlineRegressions(unittest.TestCase):
    def exchange_at(self, delay, callback_delay=0.0, timeout=None):
        clock = SimpleNamespace(now=0.0)
        class Port(MemoryPort):
            def __init__(self):
                super().__init__(); self.timeout = 5.0; self.observed = []; self.delay = 0.0
            def read(self, n):
                self.observed.append(self.timeout); clock.now += self.delay
                return super().read(n)
        def callback(_): clock.now += callback_delay
        with patch.object(wire, 'time', SimpleNamespace(monotonic=lambda: clock.now)):
            port = Port(); client = wire.SerialClient(port); client.open_link()
            client.on_frame = callback; port.delay = delay
            if timeout:
                with self.assertRaises(timeout): client.exchange(wire.IDS['CONTROL'])
            else: self.assertEqual(len(client.exchange(wire.IDS['CONTROL'])), 32)
            self.assertEqual(port.timeout, 5.0)
            self.assertLessEqual(port.observed[-1], 2.4)

    def test_reply_just_before_deadline_succeeds(self): self.exchange_at(2.399)
    def test_reply_exactly_at_deadline_is_rejected(self): self.exchange_at(2.4, timeout=TimeoutError)
    def test_reply_after_deadline_is_rejected(self): self.exchange_at(2.5, timeout=TimeoutError)
    def test_callback_crossing_deadline_is_rejected(self): self.exchange_at(2.3, .2, TimeoutError)


if __name__ == '__main__': unittest.main()
