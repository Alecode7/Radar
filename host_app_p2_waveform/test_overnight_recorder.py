"""Offline tests. Temporary evidence is retained; these tests delete no files."""

from __future__ import annotations

import csv
from dataclasses import fields
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import overnight_recorder as module
    from .overnight_recorder import OvernightRecorder, load_sleep_log
    from .parsers import SleepStatus, parse_sleep_line
else:
    import overnight_recorder as module
    from overnight_recorder import OvernightRecorder, load_sleep_log
    from parsers import SleepStatus, parse_sleep_line


class OvernightRecorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # TemporaryDirectory would recursively delete evidence during cleanup.
        cls.evidence_dir = Path(tempfile.mkdtemp(prefix="overnight_recorder_tests_"))

    def setUp(self) -> None:
        self.directory = self.evidence_dir / self._testMethodName
        self.directory.mkdir()
        self.base = datetime(2026, 10, 27, 23, 59, 58).timestamp()

    def recorder(self, metadata: dict | None = None) -> OvernightRecorder:
        recorder = OvernightRecorder(self.directory, clock=lambda: self.base)
        self.addCleanup(recorder.close)
        recorder.start(metadata or {}, self.base)
        return recorder

    def status(self, bed: bool = True, bv: bool = True, br: int = 18, **extra) -> SleepStatus:
        return SleepStatus(
            has_person=True, is_active=False, in_bed=bed,
            breath_valid=bv, breath_rate=br, **extra,
        )

    def rows(self, recorder: OvernightRecorder) -> list[dict]:
        with recorder.csv_path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def metadata(self, recorder: OvernightRecorder) -> dict:
        return json.loads(recorder.csv_path.with_suffix(".json").read_text(encoding="utf-8"))

    def log(self, text: str, name: str = "mrs6130_sleep_20261027_235958.txt") -> Path:
        path = self.directory / name
        path.write_text(text, encoding="utf-8-sig")
        return path

    def test_multi_reentry_retains_all_status_and_all_raw_fields(self) -> None:
        recorder = self.recorder()
        for i, bed in enumerate((False, True, True, False, True, False)):
            recorder.add_status(
                self.status(
                    bed, bed_enter_count=99 if i < 3 else 0,
                    raw={"P": 1, "BED": int(bed), "FutureField": i},
                ),
                self.base + i,
            )
        summary = recorder.summary()
        self.assertEqual(summary["count"], 6)
        self.assertEqual(summary["bed_samples"], 3)
        self.assertEqual(summary["algorithm_bed_entries"], 2)
        self.assertEqual(summary["algorithm_bed_exits"], 2)
        rows = [r for r in self.rows(recorder) if r["row_type"] == "status"]
        self.assertEqual(len(rows), 6)
        self.assertEqual(json.loads(rows[-1]["raw_json"])["FutureField"], 5)
        self.assertEqual(rows[-1]["bed_enter_count"], "0")
        self.assertTrue(
            {f.name for f in fields(SleepStatus)} - {"raw"} <= rows[0].keys()
        )
        self.assertTrue(recorder.csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertTrue(recorder.csv_path.read_bytes().endswith(b"\r\n"))

    def test_gap_is_unknown_and_events_finish_never_extend_dwell(self) -> None:
        recorder = self.recorder()
        for seconds in (0, 1, 31):
            recorder.add_status(self.status(), self.base + seconds)
            if seconds == 1:
                recorder.add_event("用户标记", self.base + 15)
        summary = recorder.summary()
        self.assertEqual(summary["gaps_gt10"], 1)
        self.assertEqual(summary["span_s"], 31)
        self.assertEqual(summary["observed_s"], 2)
        self.assertEqual(summary["unknown_s"], 29)
        self.assertEqual(summary["bed_observed_s"], 2)
        report = recorder.finish(self.base + 3600)
        self.assertEqual(recorder.summary(), summary)
        text = report.read_text(encoding="utf-8-sig")
        self.assertIn("未知时长：29.000 秒", text)
        self.assertIn("不是睡眠时长", text)
        self.assertIn("末样本至结束均未观测", text)
        self.assertIn("不代表实际上下床次数", text)

    def test_expected_interval_is_capped_at_five_seconds(self) -> None:
        recorder = self.recorder({"expected_interval_s": 60})
        recorder.add_status(self.status(), self.base)
        recorder.add_status(self.status(False), self.base + 8)
        recorder.add_status(self.status(False), self.base + 19)
        summary = recorder.summary()
        self.assertEqual(summary["dwell_cap_s"], 5)
        self.assertEqual(summary["observed_s"], 10)
        self.assertEqual(summary["unknown_s"], 9)
        self.assertEqual(summary["bed_observed_s"], 5)
        self.assertEqual(summary["gaps_gt10"], 1)
        self.assertEqual(self.metadata(recorder)["dwell_cap_s"], 5)

    def test_short_intervals_duplicates_and_exact_ten_second_gap(self) -> None:
        recorder = self.recorder({"expected_interval_s": 2})
        for seconds in (0, 0, 0.5, 10.5):
            recorder.add_status(self.status(), self.base + seconds)
        summary = recorder.summary()
        self.assertEqual(summary["count"], 4)
        self.assertEqual(summary["observed_s"], 2.5)
        self.assertEqual(summary["unknown_s"], 8)
        self.assertEqual(summary["gaps_gt10"], 0)
        self.assertEqual(summary["algorithm_bed_entries"], 1)

    def test_bv_controls_valid_breath_average_not_stale_br(self) -> None:
        recorder = self.recorder()
        for i, (bv, br) in enumerate(((False, 99), (True, 0), (True, 18), (True, 20))):
            recorder.add_status(self.status(bv=bv, br=br), self.base + i)
        recorder.add_status(self.status(False, True, 70), self.base + 4)
        summary = recorder.summary()
        self.assertEqual(summary["breath_valid_samples"], 4)
        self.assertEqual(summary["breath_output_samples"], 4)
        self.assertEqual(summary["br_samples"], 2)
        self.assertEqual(summary["br_sum"], 38)
        self.assertEqual(summary["br_avg"], 19)

    def test_heart_rate_requires_known_nonnegative_fresh_age(self) -> None:
        recorder = self.recorder()
        ages = (None, 10.001, -1, float("nan"), float("inf"), 0, 10)
        for i, age in enumerate(ages):
            recorder.add_status(self.status(), self.base + i, 60, age)
        recorder.add_status(self.status(), self.base + 7, 0, 0)
        recorder.add_status(self.status(), self.base + 8, -60, 0)
        recorder.add_status(self.status(False), self.base + 9, 80, 0)
        summary = recorder.summary()
        self.assertEqual(summary["hr_samples"], 2)
        self.assertEqual(summary["hr_sum"], 120)
        self.assertEqual(summary["hr_avg"], 60)
        flags = [
            int(r["hr_valid"]) for r in self.rows(recorder) if r["row_type"] == "status"
        ]
        self.assertEqual(flags, [0, 0, 0, 0, 0, 1, 1, 0, 0, 0])

    def test_duplicate_finish_is_idempotent(self) -> None:
        recorder = self.recorder()
        recorder.add_status(self.status(), self.base)
        report = recorder.finish(self.base + 5)
        csv_bytes = recorder.csv_path.read_bytes()
        report_bytes = report.read_bytes()
        metadata_bytes = recorder.csv_path.with_suffix(".json").read_bytes()
        self.assertEqual(recorder.finish(self.base + 9999), report)
        self.assertEqual(recorder.csv_path.read_bytes(), csv_bytes)
        self.assertEqual(report.read_bytes(), report_bytes)
        self.assertEqual(recorder.csv_path.with_suffix(".json").read_bytes(), metadata_bytes)
        self.assertEqual(len(list(self.directory.glob("*_report.txt"))), 1)
        self.assertEqual(recorder.summary()["observed_s"], 0)
        with self.assertRaises(RuntimeError):
            recorder.add_status(self.status(), self.base + 10)

    def test_close_does_not_mark_finish_or_generate_report(self) -> None:
        recorder = self.recorder()
        recorder.add_status(self.status(), self.base)
        summary = recorder.summary()
        recorder.close()
        recorder.close()
        self.assertEqual(recorder.summary(), summary)
        self.assertIsNone(self.metadata(recorder)["finished_at"])
        self.assertEqual(list(self.directory.glob("*_report.txt")), [])
        with self.assertRaises(RuntimeError):
            recorder.add_event("late")
        self.assertTrue(recorder.finish(self.base + 1000).is_file())
        self.assertEqual(recorder.summary(), summary)

    def test_empty_lifecycle_and_empty_session_report(self) -> None:
        recorder = OvernightRecorder(self.directory)
        self.assertIsNone(recorder.csv_path)
        self.assertIsNone(recorder.finish())
        recorder.close()
        self.assertIsNone(recorder.summary()["first"])
        self.assertIsNone(recorder.summary()["last"])
        self.assertIsNone(recorder.summary()["br_avg"])
        self.assertIsNone(recorder.summary()["hr_avg"])
        recorder.start({}, self.base)
        self.addCleanup(recorder.close)
        self.assertIn("状态样本数：0", recorder.finish(self.base + 100).read_text("utf-8-sig"))
        self.assertEqual(recorder.summary()["span_s"], 0)

    def test_unique_filenames_and_restarting_instance(self) -> None:
        first = self.recorder()
        second = self.recorder()
        self.assertNotEqual(first.csv_path, second.csv_path)
        self.assertRegex(first.csv_path.name, r"^mrs6130_night_\d{8}_\d{6}_\d{6}\.csv$")
        first.add_status(self.status(), self.base)
        old_path = first.csv_path
        old_report = first.finish(self.base + 1)
        first.start({}, self.base)
        self.assertNotEqual(first.csv_path, old_path)
        self.assertEqual(first.summary()["count"], 0)
        self.assertTrue(old_path.is_file())
        self.assertTrue(old_report.is_file())
        with self.assertRaises(RuntimeError):
            first.start({}, self.base)

    def test_metadata_persists_immediately_without_aliasing(self) -> None:
        metadata = {"user": {"name": "测试"}, "source": "raw"}
        recorder = self.recorder(metadata)
        metadata["user"]["name"] = "changed"
        value = {"reason": "手动标记"}
        recorder.set_metadata("note", value)
        value["reason"] = "changed"
        saved = self.metadata(recorder)
        self.assertEqual(saved["metadata"]["user"]["name"], "测试")
        self.assertEqual(saved["metadata"]["note"]["reason"], "手动标记")
        self.assertIsNone(saved["finished_at"])
        with self.assertRaises(TypeError):
            recorder.set_metadata("invalid", object())
        self.assertNotIn("invalid", self.metadata(recorder)["metadata"])

    def test_bad_timestamps_do_not_write_or_change_summary(self) -> None:
        recorder = self.recorder()
        recorder.add_status(self.status(), self.base)
        summary = recorder.summary()
        contents = recorder.csv_path.read_bytes()
        for stamp in (self.base - 1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                recorder.add_status(self.status(), stamp)
        self.assertEqual(recorder.summary(), summary)
        self.assertEqual(recorder.csv_path.read_bytes(), contents)
        summary["count"] = 999
        self.assertEqual(recorder.summary()["count"], 1)

    def test_invalid_start_metadata_creates_no_files(self) -> None:
        recorder = OvernightRecorder(self.directory)
        for interval in (0, -1, float("inf")):
            with self.assertRaises(ValueError):
                recorder.start({"expected_interval_s": interval}, self.base)
        with self.assertRaises(TypeError):
            recorder.start({"bad": object()}, self.base)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_explicit_zero_timestamp_and_injected_clock(self) -> None:
        recorder = OvernightRecorder(self.directory, clock=lambda: self.base)
        self.addCleanup(recorder.close)
        recorder.start({}, 0)
        self.assertEqual(self.metadata(recorder)["started_at"], 0)
        recorder.add_event("zero", 0)
        recorder.add_event("clock")
        self.assertEqual(float(self.rows(recorder)[1]["timestamp"]), 0)
        self.assertEqual(float(self.rows(recorder)[2]["timestamp"]), self.base)
        recorder.finish()
        self.assertEqual(self.metadata(recorder)["finished_at"], self.base)

    def test_status_write_failure_is_visible_and_stops_further_writes(self) -> None:
        recorder = self.recorder()
        recorder.add_status(self.status(), self.base)
        with patch.object(module.os, "fsync", side_effect=OSError("disk unavailable")):
            with self.assertRaisesRegex(OSError, "disk unavailable"):
                recorder.add_status(self.status(), self.base + 1)
        self.assertEqual(recorder.summary()["count"], 1)
        self.assertIn("disk unavailable", recorder.summary()["write_error"])
        with self.assertRaisesRegex(RuntimeError, "write failure"):
            recorder.add_status(self.status(), self.base + 2)
        report = recorder.finish(self.base + 3)
        self.assertIn("记录不完整", report.read_text("utf-8-sig"))
        self.assertIn("disk unavailable", self.metadata(recorder)["write_error"])

    def test_metadata_write_failure_is_raised_and_latched(self) -> None:
        recorder = self.recorder({"old": True})
        with patch.object(module.os, "fsync", side_effect=OSError("metadata failed")):
            with self.assertRaisesRegex(OSError, "metadata failed"):
                recorder.set_metadata("new", True)
        with self.assertRaisesRegex(RuntimeError, "write failure"):
            recorder.add_event("must not disappear")
        recorder.finish(self.base + 1)
        saved = self.metadata(recorder)
        self.assertTrue(saved["metadata"]["old"])
        self.assertNotIn("new", saved["metadata"])
        self.assertIn("metadata failed", saved["write_error"])

    def test_finish_report_failure_can_be_retried_without_duplicate_event(self) -> None:
        recorder = self.recorder()
        original_open = Path.open

        def failing_open(path, *args, **kwargs):
            if path.name.endswith("_report.txt"):
                raise OSError("report write failed")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", failing_open):
            with self.assertRaisesRegex(OSError, "report write failed"):
                recorder.finish(self.base + 1)
        report = recorder.finish(self.base + 2)
        self.assertTrue(report.is_file())
        events = [r["event"] for r in self.rows(recorder) if r["row_type"] == "event"]
        self.assertEqual(events.count("monitoring_finished"), 1)
        self.assertEqual(self.metadata(recorder)["finished_at"], self.base + 1)

    def test_replay_header_date_overrides_filename_and_midnight_wraps(self) -> None:
        payload = "SLEEP P=1 A=0 BED=1 BV=1 BR=18 Future=42"
        path = self.log(
            "==== MRS6130 sleep radar log 2026-10-27 23:59:58 ====\n"
            f"[23:59:59.500] CONTROL {payload}\n"
            "[00:00:00.000] HRRAW HRRAW BIN=1\n"
            f"[00:00:01.250] CONTROL {payload}\n",
            "mrs6130_sleep_20200101_235958.txt",
        )
        replay = load_sleep_log(path)
        self.assertEqual([p for _, p in replay], [payload, payload])
        self.assertEqual(replay[1][0] - replay[0][0], 1.75)
        self.assertEqual(
            datetime.fromtimestamp(replay[1][0]), datetime(2026, 10, 28, 0, 0, 1, 250000),
        )

    def test_replay_filename_date_and_only_valid_payloads(self) -> None:
        path = self.log(
            "[23:59:58.000] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=18\n"
            "[23:59:58.100] SYS quoted SLEEP P=1 A=0 BED=1 BV=1 BR=88\n"
            "[23:59:58.200] CONTROL SLEEP P=1 A=0 BED=1 BV=1\n"
            "[23:59:58.300] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=18.5\n"
            "[23:59:58.400] CONTROL SLEEP P=1 A=0 BED=2 BV=1 BR=18\n"
            "[23:59:58.500] HRRAW SLEEP P=1 A=0 BED=1 BV=1 BR=18\n"
            "[23:59:58.600] CONTROL P=1 A=0 BED=1 BV=1 BR=19 SLEEP broken\n"
            "[25:99:58.700] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=19\n"
            "SLEEP P=1 A=0 BED=1 BV=1 BR=19\n"
            "[00:00:02] SLEEP P=0 A=0 BED=0 BV=0 BR=0\n"
        )
        replay = load_sleep_log(path)
        self.assertEqual(len(replay), 2)
        self.assertTrue(replay[0][1].startswith("SLEEP P="))
        self.assertEqual(datetime.fromtimestamp(replay[0][0]).date(), datetime(2026, 10, 27).date())
        self.assertEqual(replay[1][0] - replay[0][0], 4)

    def test_replay_missing_date_is_not_replaced_by_today(self) -> None:
        path = self.log("[10:00:00] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=18\n", "raw.txt")
        with self.assertRaisesRegex(ValueError, "no local date"):
            load_sleep_log(path)
        path = self.log("only noise\n[10:00:00] SYS no status\n", "noise.txt")
        self.assertEqual(load_sleep_log(path), [])

    def test_replay_exact_chinese_receive_prefix_and_not_arbitrary_text(self) -> None:
        payload = "SLEEP P=0 A=0 BED=0 BV=0 BR=0"
        path = self.log(
            f"[23:24:12.223] CONTROL 控制收← {payload}\n"
            f"[23:24:13.223] CONTROL {payload}\n"
            f"[23:24:14.223] {payload}\n"
            f"[23:24:15.223] CONTROL 文本提到 {payload}\n"
            f"[23:24:16.223] SYS 控制收← {payload}\n"
            f"[23:24:17.223] CONTROL 控制发→ {payload}\n"
        )
        replay = load_sleep_log(path)
        self.assertEqual([line for _, line in replay], [payload] * 3)
        self.assertEqual(
            datetime.fromtimestamp(replay[0][0]), datetime(2026, 10, 27, 23, 24, 12, 223000),
        )

    def test_replay_small_backward_jump_is_not_a_new_day(self) -> None:
        payload = "SLEEP P=1 A=0 BED=1 BV=1 BR=18"
        path = self.log(
            f"[10:00:02] CONTROL {payload}\n"
            f"[10:00:01] CONTROL {payload}\n"
            f"[10:00:03] CONTROL {payload}\n"
        )
        replay = load_sleep_log(path)
        self.assertEqual(len(replay), 2)
        self.assertEqual(replay[1][0] - replay[0][0], 1)

    def test_replay_explicit_dates_and_repeated_headers(self) -> None:
        payload = "SLEEP P=1 A=0 BED=1 BV=1 BR=18"
        path = self.log(
            f"[2026-12-31 23:59:59.999999] CONTROL {payload}\n"
            "==== MRS6130 sleep radar log 2027-01-01 00:00:00 ====\n"
            f"[00:00:00.000001] CONTROL {payload}\n",
            "undated.txt",
        )
        replay = load_sleep_log(path)
        self.assertEqual(len(replay), 2)
        self.assertEqual(datetime.fromtimestamp(replay[1][0]).year, 2027)
        self.assertAlmostEqual(replay[1][0] - replay[0][0], 0.000002, places=6)

    def test_replay_can_feed_the_same_durable_recorder(self) -> None:
        path = self.log(
            "[23:59:59] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=18\n"
            "[00:00:00] CONTROL SLEEP P=1 A=0 BED=0 BV=0 BR=0\n"
            "[00:00:01] CONTROL SLEEP P=1 A=0 BED=1 BV=1 BR=20\n"
        )
        replay = load_sleep_log(path)
        recorder = OvernightRecorder(self.directory)
        self.addCleanup(recorder.close)
        recorder.start({"source_log": str(path)}, replay[0][0])
        for stamp, payload in replay:
            recorder.add_status(parse_sleep_line(payload), stamp)
        recorder.finish(replay[-1][0])
        self.assertEqual(recorder.summary()["algorithm_bed_entries"], 2)
        self.assertEqual(recorder.summary()["br_avg"], 19)
        self.assertEqual(recorder.summary()["hr_samples"], 0)


if __name__ == "__main__":
    unittest.main()
