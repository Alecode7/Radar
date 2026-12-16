from __future__ import annotations

import csv
from io import StringIO
import unittest

from session_export import SESSION_CSV_FIELDS, render_session_csv, render_session_report


class SessionExportTests(unittest.TestCase):
    def test_render_session_report_contains_onset_quality_and_summary(self) -> None:
        text = render_session_report(
            {
                "generated_at": "2026-08-11 13:36:43",
                "estimated_sleep_onset_at": "13:12:21",
                "sleep_confirmed_at": "13:17:23",
                "sleep_quality_score": "86/100（优秀）",
                "sleep_quality_confidence": "高 92%",
                "heart_coverage": "40% (20/50)",
                "stream_integrity": "完整，未检测到超过10秒的断流",
            }
        )

        self.assertIn("估计入睡时间：13:12:21", text)
        self.assertIn("睡眠确认时间：13:17:23", text)
        self.assertIn("睡眠质量评分：86/100（优秀）", text)
        self.assertIn("评分数据可信度：高 92%", text)
        self.assertIn("心率输出覆盖率：40% (20/50)", text)
        self.assertIn("数据完整性：完整", text)

    def test_render_session_csv_keeps_fixed_columns_and_values(self) -> None:
        text = render_session_csv(
            (
                {
                    "time": "15:51:00.000",
                    "P": 1,
                    "BED": 1,
                    "BR": 19,
                    "HR": 64,
                    "motion_score": 0,
                    "alerts": "",
                    "ignored": "not exported",
                },
            )
        )
        rows = list(csv.DictReader(StringIO(text)))
        self.assertEqual(tuple(rows[0]), SESSION_CSV_FIELDS)
        self.assertEqual(rows[0]["HR"], "64")
        self.assertEqual(rows[0]["BR"], "19")
        self.assertNotIn("ignored", rows[0])


if __name__ == "__main__":
    unittest.main()
