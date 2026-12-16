"""Offline report tests. Generated fixtures are retained, never deleted."""
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from overnight_recorder import OvernightRecorder, CSV_FIELDS
from parsers import SleepStatus
from sleep_report import analyze_monitoring_csv, render_monitoring_html, write_monitoring_report, clock

EVIDENCE = Path('D:/REA/workspace/sleep-report-upgrade-20261029/test-output')


class SleepReportTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName + '-', dir=EVIDENCE))
        self.base = datetime(2026, 10, 28, 23, 59, 58, tzinfo=timezone(timedelta(hours=8))).timestamp()

    def record(self, rows, *, cap=2, finish=None, events=()):
        recorder = OvernightRecorder(self.root)
        recorder.start({'expected_interval_s': cap, 'firmware_marker': 'UART_CALIB_STORE_20261029_V6'}, self.base)
        for item in rows:
            seconds, bed, state, *options = item
            extra = options[0] if options else {}
            status = SleepStatus(has_person=bed, in_bed=bed, is_active=extra.get('active', False),
                                 sleep_state=state, breath_valid=extra.get('bv', True),
                                 breath_rate=extra.get('br', 18), turn_event=extra.get('turn', False),
                                 in_bed_frames=extra.get('BT', 0), raw={})
            recorder.add_status(status, self.base + seconds,
                                heart_rate=extra.get('hr', 0), heart_age_s=extra.get('age'))
        for seconds, label in events:
            recorder.add_event(label, self.base + seconds)
        if finish is not None:
            recorder.finish(self.base + finish)
        else:
            recorder.close()
        return recorder.csv_path

    def test_known_intervals_and_separate_quiet_sleep(self):
        path = self.record([(0, False, 0), (2, True, 2), (4, True, 2),
                            (6, True, 3), (8, False, 0), (9, False, 0)], finish=9)
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['observed_s'], 9)
        self.assertEqual(r['bed_s'], 6)
        self.assertEqual(r['state_seconds']['quiet'], 4)
        self.assertEqual(r['state_seconds']['sleep'], 2)
        self.assertEqual(r['sessions'][0]['onset'], self.base + 2)
        self.assertEqual(r['sessions'][0]['confirmed'], self.base + 6)

    def test_gap_remains_unknown_and_splits_uncertain_sessions(self):
        path = self.record([(0, True, 3), (1, True, 3), (31, True, 3), (32, False, 0)], cap=1, finish=32)
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['bed_s'], 3)
        self.assertEqual(r['unknown_s'], 29)
        self.assertEqual(len(r['sessions']), 2)
        self.assertIn('边界未确认', r['sessions'][0]['end_note'])
        self.assertEqual(r['observed_s'] + r['unknown_s'], r['span_s'])

    def test_final_sample_and_monitor_edges_never_extend_sleep(self):
        path = self.record([(5, True, 3)], finish=100)
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['bed_s'], 0)
        self.assertEqual(r['unknown_s'], 100)
        self.assertEqual(r['observed_s'], 0)

    def test_multisession_counters_not_added(self):
        path = self.record([(0, True, 2, {'BT': 90000}), (2, False, 0),
                            (4, True, 2, {'BT': 90000}), (6, False, 0)], finish=6)
        r = analyze_monitoring_csv(path)
        self.assertEqual(len(r['sessions']), 2)
        self.assertEqual(r['bed_s'], 4)

    def test_only_valid_breath_and_fresh_in_bed_hr_used(self):
        path = self.record([(0, True, 2, {'bv': False, 'br': 99, 'hr': 70, 'age': 11}),
                            (2, False, 0, {'bv': True, 'br': 88, 'hr': 80, 'age': 0}),
                            (4, True, 2, {'bv': True, 'br': 18, 'hr': 64, 'age': 2}),
                            (6, True, 2, {'bv': True, 'br': 0, 'hr': 65, 'age': None})], finish=6)
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['breath']['count'], 1)
        self.assertEqual(r['breath']['mean'], 18)
        self.assertEqual(r['heart']['count'], 1)
        self.assertEqual(r['heart']['mean'], 64)
        self.assertAlmostEqual(r['breath_coverage'], 100/3)

    def test_invalid_vitals_are_not_zero_filled_or_joined(self):
        path = self.record([(0, True, 2), (1, True, 2, {'bv': False}),
                            (2, True, 2)], cap=1, finish=2)
        r = analyze_monitoring_csv(path)
        self.assertEqual(len(r['br_series']), 2)
        self.assertEqual(r['breath']['min'], 18)
        self.assertEqual(r['heart']['mean'], None)

    def test_empty_record_has_no_fabricated_bed_or_score(self):
        path = self.record([], finish=20)
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['samples'], 0)
        self.assertEqual(r['unknown_s'], 20)
        self.assertEqual(r['bed_s'], 0)
        html = render_monitoring_html(r)
        self.assertIn('没有有效状态', ' '.join(r['issues']))
        self.assertIn('尚无有效状态数据', html)
        self.assertIn('无有效输出', html)

    def test_cross_midnight_uses_full_dates(self):
        path = self.record([(0, True, 2), (5, False, 0)], cap=5, finish=5)
        r = analyze_monitoring_csv(path)
        self.assertIn('2026-10-28', clock(r['started_at'], full=True))
        self.assertIn('2026-10-29', clock(r['ended_at'], full=True))

    def test_live_tail_is_unknown_not_sleep(self):
        path = self.record([(0, True, 3), (2, True, 3)])
        r = analyze_monitoring_csv(path, live=True, snapshot_at=self.base + 30)
        self.assertEqual(r['bed_s'], 2)
        self.assertEqual(r['unknown_s'], 28)
        self.assertIn('进行中快照', render_monitoring_html(r))

    def test_report_is_self_contained_and_escapes_labels(self):
        path = self.record([(0, True, 2), (2, False, 0)], finish=2,
                           events=[(1, '<script>alert("x")</script>')])
        html = render_monitoring_html(analyze_monitoring_csv(path))
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('src="http', html)
        self.assertIn('不等于0分', html)

    def test_report_generation_preserves_csv_and_original_txt(self):
        path = self.record([(0, True, 2), (2, False, 0)], finish=2)
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        txt = path.with_name(path.stem + '_report.txt')
        previous_txt = txt.read_bytes()
        result = write_monitoring_report(path)
        self.assertEqual(result.suffix, '.html')
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertEqual(txt.read_bytes(), previous_txt)

    def test_missing_metadata_is_conservative(self):
        path = self.root / 'mrs6130_night_no_metadata.csv'
        with path.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for t in (0, 20):
                writer.writerow({'row_type':'status', 'timestamp':self.base+t,
                                 'in_bed':'True','is_active':'False','sleep_state':3,
                                 'breath_valid':'True','breath_rate':18,'turn_event':'False'})
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['dwell_cap_s'], 1)
        self.assertEqual(r['bed_s'], 1)
        self.assertEqual(r['unknown_s'], 19)
        self.assertTrue(r['issues'])

    def test_malformed_status_breaks_observation_continuity(self):
        path = self.root / 'mrs6130_night_bad.csv'
        keys = ['row_type','timestamp','in_bed','is_active','sleep_state','breath_valid','breath_rate','turn_event']
        with path.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(keys)
            for t, br in ((0, 18), (1, 'bad'), (2, 18)):
                writer.writerow(['status',self.base+t,'True','False',3,'True',br,'False'])
        r = analyze_monitoring_csv(path)
        self.assertEqual(r['skipped'], 1)
        self.assertEqual(r['bed_s'], 0)
        self.assertEqual(r['unknown_s'], 2)

    def test_wrong_csv_schema_reports_a_clear_error(self):
        path = self.root / 'session.csv'
        path.write_text('time,P,BED\n12:00:00,1,1\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '整次监测CSV'):
            analyze_monitoring_csv(path)


if __name__ == '__main__':
    unittest.main()
