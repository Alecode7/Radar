from __future__ import annotations

from itertools import permutations
import math
import unittest

if __package__:
    from .parsers import Point, parse_sleep_line
    from .target_position import (
        DEFAULT_BIN_SIZE_CM,
        ReferenceZone,
        TargetPosition,
        parse_target_line,
        position_from_points,
        range_hint_from_status,
    )
else:
    from parsers import Point, parse_sleep_line
    from target_position import (
        DEFAULT_BIN_SIZE_CM,
        ReferenceZone,
        TargetPosition,
        parse_target_line,
        position_from_points,
        range_hint_from_status,
    )


def point(x: int, y: int = 100, z: int = 0, **kwargs) -> Point:
    return Point(kind=kwargs.pop("kind", "motion"), x_cm=x, y_cm=y, z_cm=z, **kwargs)


class TargetLineTests(unittest.TestCase):
    def test_explicit_report_keeps_signed_coordinates_source_and_count(self) -> None:
        self.assertEqual(
            parse_target_line("TARGET V=1 X=-24 Y=125 Z=-9 N=4 SRC=firmware", 12.5),
            TargetPosition(12.5, -24.0, 125.0, -9.0, "firmware", 4),
        )

    def test_optional_fields_and_reordered_whitespace(self) -> None:
        self.assertEqual(
            parse_target_line("  TARGET\tZ=2 Y=100 V=1 X=+3\r\n", 0.0),
            TargetPosition(0.0, 3.0, 100.0, 2.0, "TARGET"),
        )

    def test_valid_origin_is_distinct_from_zero_validity_clear(self) -> None:
        origin = parse_target_line("TARGET V=1 X=0 Y=0 Z=0", 1.0)
        self.assertIsNotNone(origin)
        self.assertFalse(ReferenceZone().contains(origin))
        self.assertIsNone(parse_target_line("TARGET V=0 X=0 Y=0 Z=0", 2.0))
        self.assertIsNone(parse_target_line("TARGET V=0", 3.0))

    def test_outside_reference_remains_a_real_unclamped_position(self) -> None:
        position = parse_target_line("TARGET V=1 X=200 Y=-30 Z=90", 1.0)
        self.assertEqual(position, TargetPosition(1.0, 200, -30, 90, "TARGET"))
        self.assertFalse(ReferenceZone().contains(position))

    def test_malformed_or_ambiguous_lines_fail_closed(self) -> None:
        lines = (
            "", "TARGET", "TARGET X=1 Y=2 Z=3", "TARGET V=2 X=1 Y=2 Z=3",
            "TARGET V=-1 X=1 Y=2 Z=3", "TARGET V=01 X=1 Y=2 Z=3",
            "TARGET V=1 X=1 Y=2", "TARGET V=1 X=1 Y=2 Z=3 V=0",
            "TARGET V=1 X=1 X=2 Y=2 Z=3", "TARGET V=1 X=1 Y=2 Z=3 junk",
            "TARGET V=1 X=1 Y=2 Z=3 N=0", "TARGET V=1 X=1 Y=2 Z=3 N=-1",
            "TARGET V=1 X=1 Y=2 Z=3 N=65536", "TARGET V=1 X=1 Y=2 Z=3 SRC=",
            "TARGET V=1 X=1 Y=2 Z=3 SRC=a=b", "TARGET V=1 X=1 Y=2 Z=3 Q=1",
            "NOTTARGET V=1 X=1 Y=2 Z=3", "SLEEP TARGET V=1 X=1 Y=2 Z=3",
        )
        for line in lines:
            with self.subTest(line=line):
                self.assertIsNone(parse_target_line(line, 1.0))

    def test_coordinates_are_exact_bounded_integer_tokens_on_every_axis(self) -> None:
        for axis in ("X", "Y", "Z"):
            for value in ("nan", "inf", "-inf", "1.0", "1e2", "2cm", "3,", "",
                          "32768", "-32769", "9" * 5000, "１２"):
                fields = {"X": "0", "Y": "100", "Z": "0", axis: value}
                line = "TARGET V=1 " + " ".join(f"{k}={v}" for k, v in fields.items())
                with self.subTest(axis=axis, value=value[:20]):
                    self.assertIsNone(parse_target_line(line, 1.0))
        self.assertIsNotNone(parse_target_line("TARGET V=1 X=-32768 Y=32767 Z=0", 1.0))

    def test_nonfinite_timestamp_is_not_a_position(self) -> None:
        for timestamp in (math.nan, math.inf, -math.inf, True, "1"):
            self.assertIsNone(parse_target_line("TARGET V=1 X=0 Y=0 Z=0", timestamp))


class ReferenceZoneTests(unittest.TestCase):
    def test_defaults_include_all_faces_and_reject_each_outside_axis(self) -> None:
        zone = ReferenceZone()
        for coordinates in ((-50, 50, -70), (50, 180, 70), (0, 100, 0)):
            self.assertTrue(zone.contains(TargetPosition(0, *coordinates, "test")))
        for coordinates in ((-51, 100, 0), (51, 100, 0), (0, 49, 0),
                            (0, 181, 0), (0, 100, -71), (0, 100, 71),
                            (math.nan, 100, 0), (0, math.inf, 0)):
            self.assertFalse(zone.contains(TargetPosition(0, *coordinates, "test")))

    def test_custom_reference_bounds(self) -> None:
        zone = ReferenceZone(x_min=-5, x_max=5, y_min=-10, y_max=10, z_min=-2, z_max=2)
        self.assertTrue(zone.contains(TargetPosition(0, 0, 0, 0, "test")))
        self.assertFalse(zone.contains(TargetPosition(0, 0, 0, 3, "test")))


class PointPositionTests(unittest.TestCase):
    def test_most_supported_cluster_wins_without_phantom_midpoint(self) -> None:
        points = [point(-200), point(-190), point(-180),
                  point(200, snr_db=50), point(210, snr_db=50)]
        position = position_from_points(points, 7.0)
        self.assertEqual(position, TargetPosition(7, -190, 100, 0, "点云聚类候选", 3))

    def test_equal_support_uses_snr_before_distance(self) -> None:
        position = position_from_points(
            [point(0, snr_db=1), point(10, snr_db=1),
             point(200, snr_db=8), point(210, snr_db=6)], 1.0
        )
        self.assertEqual(position.x_cm, 205)
        self.assertEqual(position.count, 2)

    def test_equal_support_and_snr_uses_nearer_cluster(self) -> None:
        position = position_from_points([point(200), point(210), point(0), point(10)], 1)
        self.assertEqual(position.x_cm, 5)

    def test_exact_ties_are_deterministic_for_input_order(self) -> None:
        points = [point(-200), point(-190), point(190), point(200)]
        for ordering in permutations(points):
            self.assertEqual(position_from_points(ordering, 1).x_cm, -195)

    def test_both_motion_and_micro_contribute_without_human_classification(self) -> None:
        position = position_from_points(
            [point(0, kind="motion"), point(20, kind="micro")], 1
        )
        self.assertEqual(position, TargetPosition(1, 10, 100, 0, "点云聚类候选", 2))

    def test_neighbor_radius_is_inclusive_and_uses_z(self) -> None:
        together = position_from_points([point(0, z=0), point(0, z=45)], 1)
        apart = position_from_points([point(0, z=0), point(0, z=46)], 1)
        self.assertEqual(together.count, 2)
        self.assertEqual(together.z_cm, 22.5)
        self.assertEqual(apart.count, 1)
        self.assertEqual(apart.z_cm, 0)

    def test_diagonal_distance_does_not_merge_distant_reflections(self) -> None:
        position = position_from_points([point(0, 0, 0), point(40, 40, 0)], 1)
        self.assertEqual(position, TargetPosition(1, 0, 0, 0, "点云聚类候选"))

    def test_connected_neighbors_form_one_component(self) -> None:
        position = position_from_points([point(0), point(80), point(40)], 1)
        self.assertEqual(position.count, 3)
        self.assertEqual(position.x_cm, 40)

    def test_polar_incomplete_and_invalid_coordinates_are_never_synthesized(self) -> None:
        invalid = [
            Point("micro", range_cm=120, azimuth_deg=30, elevation_deg=10),
            Point("motion", x_cm=1, y_cm=100),
            point(math.nan), point(math.inf), point(32768), point(-32769),
            point(True), point("10"), point(0, kind="unknown"),
        ]
        self.assertIsNone(position_from_points(invalid, 1))
        self.assertEqual(position_from_points(invalid + [point(-10)], 1).x_cm, -10)

    def test_invalid_snr_does_not_discard_real_coordinates(self) -> None:
        position = position_from_points([point(0, snr_db=math.nan), point(10)], 1)
        self.assertEqual(position.count, 2)
        self.assertEqual(position.x_cm, 5)

    def test_empty_frame_and_new_frame_do_not_hold_or_smooth_old_target(self) -> None:
        self.assertEqual(position_from_points([point(-200)], 1).x_cm, -200)
        self.assertIsNone(position_from_points([], 2))
        self.assertEqual(position_from_points([point(200)], 3).x_cm, 200)
        self.assertIsNone(position_from_points([point(0)], math.nan))

    def test_input_consumption_is_capped_even_for_invalid_samples(self) -> None:
        def samples(valid: bool):
            for _ in range(300):
                yield point(10) if valid else Point("motion")
            self.fail("Consumed more than 300 input samples")

        self.assertEqual(position_from_points(samples(True), 1).count, 300)
        self.assertIsNone(position_from_points(samples(False), 1))


class RangeHintTests(unittest.TestCase):
    def test_bbin_provides_only_a_scalar_meter_hint_never_a_position(self) -> None:
        line = "SLEEP P=1 A=0 BED=1 BV=1 BR=15 Bbin=13 Bamp=400"
        status = parse_sleep_line(line)
        self.assertIsNotNone(status)
        self.assertEqual(DEFAULT_BIN_SIZE_CM, 8.0)
        hint = range_hint_from_status(status)
        self.assertIsInstance(hint, float)
        self.assertAlmostEqual(hint, 1.04)
        self.assertAlmostEqual(range_hint_from_status(status, 10.0), 1.3)
        self.assertIsNone(parse_target_line(line, 1))
        self.assertIsNone(parse_target_line("HRRAW V=1 BIN=13 AMP=400", 1))
        self.assertIsNone(position_from_points([], 1))

    def test_zero_negative_or_missing_diagnostics_provide_no_hint(self) -> None:
        prefix = "SLEEP P=1 A=0 BED=1 BV=1 BR=15"
        for fields in ("", "Bbin=13", "Bamp=400", "Bbin=0 Bamp=400",
                       "Bbin=-1 Bamp=400", "Bbin=13 Bamp=0", "Bbin=13 Bamp=-1"):
            with self.subTest(fields=fields):
                self.assertIsNone(range_hint_from_status(parse_sleep_line(f"{prefix} {fields}")))
        self.assertIsNone(range_hint_from_status(None))

    def test_invalid_bin_size_units_or_nonfinite_scale_provide_no_hint(self) -> None:
        status = parse_sleep_line("SLEEP P=1 A=0 BED=1 BV=1 BR=15 Bbin=13 Bamp=400")
        for scale in (0, -8, math.nan, math.inf, -math.inf, "8cm", "8", True, None):
            with self.subTest(scale=scale):
                self.assertIsNone(range_hint_from_status(status, scale))


if __name__ == "__main__":
    unittest.main()
