from __future__ import annotations

import math
import unittest

from heart_rate import parse_heart_raw_line
from phase_waveform import PhaseWaveformProcessor


def phase_line(
    frame: int,
    phase: float,
    *,
    target_bin: int = 13,
    active: bool = False,
    in_bed: bool = True,
) -> str:
    fields = []
    for antenna, offset in enumerate((0.0, 0.2, -0.3)):
        antenna_phase = phase + offset
        amplitude = 2000 + antenna * 500
        fields.extend(
            (
                f"I{antenna}={round(amplitude * math.cos(antenna_phase))}",
                f"Q{antenna}={round(amplitude * math.sin(antenna_phase))}",
            )
        )
    return (
        f"HRRAW F={frame} FS=5 V=1 P=1 A={1 if active else 0} "
        f"BED={1 if in_bed else 0} BIN={target_bin} ANT=2 "
        f"I=0 Q=0 AMP=1 PH=0 DPH=0 {' '.join(fields)}"
    )


def parsed(line: str, timestamp: float):
    sample = parse_heart_raw_line(line, timestamp)
    assert sample is not None
    return sample


class PhaseWaveformProcessorTests(unittest.TestCase):
    def test_unwraps_phase_across_pi_boundary(self) -> None:
        processor = PhaseWaveformProcessor()
        points = []
        for frame, phase in enumerate((3.0, 3.12, -3.10, -2.95)):
            point = processor.add_sample(parsed(phase_line(frame, phase), frame / 5.0))
            assert point is not None
            points.append(point)
        deltas = [
            current.unwrapped_phase - previous.unwrapped_phase
            for previous, current in zip(points, points[1:])
        ]
        self.assertLess(max(abs(value) for value in deltas), 0.3)

    def test_bin_change_starts_new_segment(self) -> None:
        processor = PhaseWaveformProcessor()
        first = processor.add_sample(parsed(phase_line(0, 0.1, target_bin=13), 0.0))
        second = processor.add_sample(parsed(phase_line(1, 0.2, target_bin=14), 0.2))
        assert first is not None and second is not None
        self.assertNotEqual(first.segment, second.segment)
        self.assertIn("13→14", processor.status)

    def test_activity_breaks_waveform(self) -> None:
        processor = PhaseWaveformProcessor()
        first = processor.add_sample(parsed(phase_line(0, 0.1), 0.0))
        self.assertIsNotNone(first)
        self.assertIsNone(
            processor.add_sample(parsed(phase_line(1, 0.2, active=True), 0.2))
        )
        resumed = processor.add_sample(parsed(phase_line(2, 0.3), 0.4))
        assert first is not None and resumed is not None
        self.assertNotEqual(first.segment, resumed.segment)

    def test_manual_antenna_selection_uses_requested_iq(self) -> None:
        processor = PhaseWaveformProcessor()
        processor.set_antenna(0)
        sample = parsed(phase_line(0, 0.4), 0.0)
        point = processor.add_sample(sample)
        assert point is not None
        self.assertEqual(point.antenna, 0)
        self.assertEqual((point.real, point.imag), sample.antenna_iq[0])

    def test_snapshot_builds_display_waveforms(self) -> None:
        processor = PhaseWaveformProcessor()
        for frame in range(300):
            timestamp = frame / 5.0
            phase = (
                0.8 * math.sin(2.0 * math.pi * 0.3 * timestamp)
                + 0.18 * math.sin(2.0 * math.pi * 1.1 * timestamp)
                + 0.01 * timestamp
            )
            processor.add_sample(parsed(phase_line(frame, phase), timestamp))
        snapshot = processor.snapshot(60.0)
        self.assertGreater(len(snapshot.points), 250)
        self.assertAlmostEqual(snapshot.sample_rate_hz, 5.0, places=1)
        self.assertGreater(max(abs(point.breath_wave) for point in snapshot.points), 0.1)
        self.assertGreater(max(abs(point.heart_wave) for point in snapshot.points), 0.02)

    def test_snapshot_can_read_an_older_history_window(self) -> None:
        processor = PhaseWaveformProcessor(history_seconds=600.0)
        for frame in range(600):
            timestamp = frame / 5.0
            processor.add_sample(parsed(phase_line(frame, 0.1 * timestamp), timestamp))

        snapshot = processor.snapshot(20.0, end_timestamp=60.0)

        self.assertTrue(snapshot.points)
        self.assertGreaterEqual(snapshot.points[0].timestamp, 40.0)
        self.assertLessEqual(snapshot.points[-1].timestamp, 60.0)
        self.assertEqual(processor.history_bounds(), (0.0, 119.8))

    def test_history_is_pruned_to_requested_retention(self) -> None:
        processor = PhaseWaveformProcessor(history_seconds=60.0)
        for frame in range(500):
            timestamp = frame / 5.0
            processor.add_sample(parsed(phase_line(frame, 0.05 * timestamp), timestamp))

        bounds = processor.history_bounds()
        assert bounds is not None
        self.assertGreaterEqual(bounds[0], 39.0)
        self.assertAlmostEqual(bounds[1], 99.8)


if __name__ == "__main__":
    unittest.main()
