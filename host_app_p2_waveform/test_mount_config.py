from __future__ import annotations

from decimal import Decimal
import math
import unittest

if __package__:
    from .mount_config import (
        MountConfig, MountResponse, build_get_command, build_mount_command,
        build_off_command, mount_values_from_settings, parse_mount_response,
    )
    from .target_position import ReferenceZone, TargetPosition
else:
    from mount_config import (
        MountConfig, MountResponse, build_get_command, build_mount_command,
        build_off_command, mount_values_from_settings, parse_mount_response,
    )
    from target_position import ReferenceZone, TargetPosition


def response(**changes: object) -> str:
    fields = dict(ID=7, RET=0, ENABLED=1, HEIGHT_CM=100, PITCH_DEG=30,
                  FRAME="BED", XMIN=-50, XMAX=50, YMIN=50, YMAX=180,
                  ZMIN=-70, ZMAX=70)
    fields.update(changes)
    return "SLEEPCFG " + " ".join(f"{key}={value}" for key, value in fields.items())


class MountConfigTests(unittest.TestCase):
    def test_disabled_is_exact_identity_even_with_nonzero_mount(self):
        position = TargetPosition(12.5, -17, 140, -80, "点云聚类候选", 6)
        config = MountConfig(False, 300, 80)
        self.assertEqual(config.frame, "RADAR")
        self.assertIs(config.transform_position(position), position)

    def test_zero_pitch_translates_height_and_preserves_metadata(self):
        position = TargetPosition(12.5, -17, 140, -80, "点云聚类候选", 6)
        transformed = MountConfig(True, 100, 0).transform_position(position)
        self.assertEqual(transformed, TargetPosition(12.5, -17, 140, 20,
                                                     "点云聚类候选", 6))
        self.assertEqual(position.z_cm, -80)

    def test_downward_boresight_reaches_mattress(self):
        # At 30 degrees downward, 200 cm along boresight drops 100 cm.
        position = TargetPosition(1, 8, 200, 0, "TARGET")
        config = MountConfig(True, 100, 30)
        transformed = config.transform_position(position)
        self.assertEqual(config.frame, "BED")
        self.assertEqual(transformed.x_cm, 8)
        self.assertAlmostEqual(transformed.y_cm, 100 * math.sqrt(3))
        self.assertAlmostEqual(transformed.z_cm, 0)
        self.assertTrue(config.reference_zone.contains(transformed))

    def test_height_change_moves_same_radar_target_through_bed_roi(self):
        # A 200 cm boresight return at 30 degrees is 100 cm below the chip.
        # The same return lies below, inside, then above a +/-10 cm bed slab.
        radar = TargetPosition(1, 8, 200, 0, "点云聚类候选", 4)
        zone = ReferenceZone(-50, 50, 150, 180, -10, 10)
        for height, expected_z, inside in ((80, -20, False), (100, 0, True),
                                           (120, 20, False)):
            with self.subTest(height_cm=height):
                parsed = parse_mount_response(response(HEIGHT_CM=height, YMIN=150,
                                                       ZMIN=-10, ZMAX=10))
                self.assertIsNotNone(parsed)
                config = parsed.config
                position = config.transform_position(radar)
                self.assertEqual(config.reference_zone, zone)
                self.assertAlmostEqual(position.y_cm, 100 * math.sqrt(3))
                self.assertAlmostEqual(position.z_cm, expected_z)
                self.assertEqual(zone.contains(position), inside)
                self.assertEqual((position.x_cm, position.timestamp,
                                  position.source, position.count),
                                 (8, 1, "点云聚类候选", 4))
        self.assertEqual(radar, TargetPosition(1, 8, 200, 0, "点云聚类候选", 4))

    def test_height_changes_cross_both_inclusive_default_roi_faces(self):
        radar = TargetPosition(0, 0, 100, -100, "TARGET")
        for height, expected_z, inside in ((29, -71, False), (30, -70, True),
                                           (170, 70, True), (171, 71, False)):
            with self.subTest(height_cm=height):
                config = MountConfig(True, height, 0)
                position = config.transform_position(radar)
                self.assertEqual(position.z_cm, expected_z)
                self.assertEqual(config.reference_zone.contains(position), inside)

    def test_known_world_position_independent_of_mount_pitch(self):
        # Inverse-project a known mattress-frame target into radar coordinates.
        for pitch in (0, 20, 45, 80):
            for height in (0, 100, 300):
                with self.subTest(pitch=pitch, height=height):
                    sine = math.sin(math.radians(pitch))
                    cosine = math.cos(math.radians(pitch))
                    world_y, world_z = 120, 25
                    radar = TargetPosition(4, -12,
                                           world_y * cosine - (world_z - height) * sine,
                                           world_y * sine + (world_z - height) * cosine,
                                           "firmware", 3)
                    result = MountConfig(True, height, pitch).transform_position(radar)
                    self.assertAlmostEqual(result.y_cm, world_y)
                    self.assertAlmostEqual(result.z_cm, world_z)
                    self.assertEqual((result.x_cm, result.timestamp, result.source, result.count),
                                     (-12, 4, "firmware", 3))

    def test_readback_bounds_are_not_transformed_or_clamped(self):
        config = MountConfig(True, 100, 30, -10, 10, 0, 200, -5, 35)
        self.assertEqual(config.reference_zone, ReferenceZone(-10, 10, 0, 200, -5, 35))
        result = config.transform_position(TargetPosition(0, 80, 400, 0, "TARGET"))
        self.assertEqual(result.x_cm, 80)
        self.assertFalse(config.reference_zone.contains(result))

    def test_config_rejects_invalid_types_ranges_and_bounds(self):
        invalid = (
            {"enabled": 1}, {"height_cm": True}, {"height_cm": 1.0},
            {"height_cm": -1}, {"height_cm": 301}, {"height_cm": math.nan},
            {"pitch_deg": -1}, {"pitch_deg": 81}, {"pitch_deg": math.inf},
            {"x_min": -32769}, {"z_max": 32768}, {"y_min": 180},
            {"x_min": 51}, {"z_max": "70"},
        )
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                MountConfig(**(dict(enabled=True, height_cm=100, pitch_deg=30) | changes))


class MountResponseTests(unittest.TestCase):
    def test_success_exposes_expected_api(self):
        parsed = parse_mount_response(response())
        self.assertIsInstance(parsed, MountResponse)
        self.assertEqual((parsed.request_id, parsed.ret), (7, 0))
        self.assertEqual(parsed.config, MountConfig(True, 100, 30))
        self.assertEqual(parsed.config.frame, "BED")

    def test_reordering_and_serial_line_endings(self):
        tokens = response().split()
        self.assertEqual(parse_mount_response(" \tSLEEPCFG\t" + " ".join(reversed(tokens[1:])) + "\r\n"),
                         parse_mount_response(response()))

    def test_off_and_variable_int16_bounds(self):
        parsed = parse_mount_response(response(ENABLED=0, FRAME="RADAR", HEIGHT_CM=0,
                                               PITCH_DEG=0, XMIN=-32768, XMAX=32767,
                                               YMIN=-200, YMAX=300, ZMIN=-100, ZMAX=0))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.config.frame, "RADAR")
        self.assertEqual(parsed.config.x_min, -32768)
        self.assertEqual(parsed.config.x_max, 32767)
        self.assertEqual(parsed.config.y_min, -200)

    def test_errors_are_readback_and_id_zero_is_error_only(self):
        for ret in (-1, -2, -3):
            for request in (0, 1, 2147483647):
                with self.subTest(ret=ret, request=request):
                    parsed = parse_mount_response(response(ID=request, RET=ret))
                    self.assertEqual((parsed.request_id, parsed.ret), (request, ret))
                    self.assertEqual(parsed.config, MountConfig(True, 100, 30))
        self.assertIsNone(parse_mount_response(response(ID=0)))
        self.assertIsNotNone(parse_mount_response(response(ID=2147483647)))

    def test_every_key_is_required_even_on_errors(self):
        tokens = response(ID=0, RET=-1).split()
        for index in range(1, len(tokens)):
            with self.subTest(missing=tokens[index]):
                self.assertIsNone(parse_mount_response(" ".join(tokens[:index] + tokens[index + 1:])))

    def test_ambiguous_or_extra_input_fails_closed(self):
        for line in (None, 3, b"SLEEPCFG", "", "SLEEPCFG", "LOG " + response(),
                     response() + " UNKNOWN=1", response() + " junk",
                     response() + " ID=7", response() + " FRAME=BED",
                     response().replace("ID=7", "ID=7=2"),
                     response().replace("ID=7", "ID="),
                     response().replace(" XMAX=", "\nXMAX=")):
            with self.subTest(line=line):
                self.assertIsNone(parse_mount_response(line))

    def test_mismatched_frame_fails_even_on_errors(self):
        for ret in (0, -1, -2, -3):
            for enabled, frame in ((1, "RADAR"), (0, "BED"), (1, "bed"), (0, "OTHER")):
                with self.subTest(ret=ret, enabled=enabled, frame=frame):
                    self.assertIsNone(parse_mount_response(response(RET=ret, ENABLED=enabled, FRAME=frame)))

    def test_integer_fields_reject_fraction_units_nan_unicode_and_huge_values(self):
        for key in ("ID", "HEIGHT_CM", "PITCH_DEG", "XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX"):
            for value in ("NaN", "inf", "1.0", "1e1", "1cm", "１", "1_0", "9" * 5000):
                with self.subTest(key=key, value=value[:20]):
                    self.assertIsNone(parse_mount_response(response(**{key: value})))

    def test_protocol_limits_order_and_enum_values(self):
        invalid = (
            {"ID": -1}, {"ID": 2147483648}, {"RET": 1}, {"RET": -4},
            {"RET": "-0"}, {"RET": "00"}, {"ENABLED": 2}, {"ENABLED": "01"},
            {"HEIGHT_CM": -1}, {"HEIGHT_CM": 301}, {"PITCH_DEG": -1}, {"PITCH_DEG": 81},
        )
        for changes in invalid:
            with self.subTest(changes=changes):
                self.assertIsNone(parse_mount_response(response(**changes)))
        for axis in ("X", "Y", "Z"):
            for low, high in ((10, 10), (10, 9), (-32769, 10), (0, 32768)):
                with self.subTest(axis=axis, low=low, high=high):
                    self.assertIsNone(parse_mount_response(response(**{axis + "MIN": low, axis + "MAX": high})))


class MountSettingsTests(unittest.TestCase):
    def test_direct_height_preferred_and_decimal_half_up_rounding(self):
        settings = dict(height_above_bed_m="1.005", height_m="bad",
                        bed_height_m="bad", pitch_deg="12.5")
        self.assertEqual(mount_values_from_settings(settings), (101, 13))
        self.assertEqual(settings["height_above_bed_m"], "1.005")
        for height, pitch in (("0", "0"), (0, 0), (Decimal("3"), Decimal("80"))):
            values = mount_values_from_settings(dict(height_above_bed_m=height, pitch_deg=pitch))
            self.assertEqual(values, (int(Decimal(str(height)) * 100), int(pitch)))
            self.assertTrue(all(type(value) is int for value in values))

    def test_floor_minus_mattress_not_floor_height(self):
        for blank in (None, "", " \t"):
            with self.subTest(blank=blank):
                settings = dict(height_above_bed_m=blank, height_m="1.20",
                                bed_height_m="0.55", pitch_deg="30")
                self.assertEqual(mount_values_from_settings(settings), (65, 30))
        self.assertEqual(mount_values_from_settings(dict(height_m="4", bed_height_m="2", pitch_deg=0)),
                         (200, 0))

    def test_direct_meters_and_floor_difference_produce_same_cm_command(self):
        direct = dict(height_above_bed_m="0.65", pitch_deg="30")
        measured_floor = dict(height_m="1.20", bed_height_m="0.55", pitch_deg="30")
        # Supplying floor measurements alongside a direct measurement must not
        # subtract the mattress height a second time.
        combined = measured_floor | direct
        configs = []
        for settings in (direct, measured_floor, combined):
            with self.subTest(settings=settings):
                height_cm, pitch_deg = mount_values_from_settings(settings)
                self.assertEqual((height_cm, pitch_deg), (65, 30))
                self.assertEqual(build_mount_command(height_cm, pitch_deg, 9),
                                 "sleepcfg mount 65 30 9")
                configs.append(MountConfig(True, height_cm, pitch_deg))
        self.assertEqual(configs, [MountConfig(True, 65, 30)] * 3)

    def test_same_numeric_height_has_distinct_above_bed_and_floor_meaning(self):
        direct = mount_values_from_settings(dict(height_above_bed_m="1.20",
                                                 bed_height_m="0.55", pitch_deg=0))
        floor = mount_values_from_settings(dict(height_m="1.20",
                                                bed_height_m="0.55", pitch_deg=0))
        self.assertEqual(direct, (120, 0))
        self.assertEqual(floor, (65, 0))
        # Misusing floor height would move this reflection 55 cm above its
        # physical mattress-frame position, changing ROI membership.
        radar = TargetPosition(0, 0, 100, -40, "TARGET")
        direct_config = MountConfig(True, *direct)
        floor_config = MountConfig(True, *floor)
        direct_position = direct_config.transform_position(radar)
        floor_position = floor_config.transform_position(radar)
        self.assertEqual((direct_position.z_cm, floor_position.z_cm), (80, 25))
        self.assertFalse(direct_config.reference_zone.contains(direct_position))
        self.assertTrue(floor_config.reference_zone.contains(floor_position))

    def test_direct_zero_wins_over_floor_values(self):
        self.assertEqual(mount_values_from_settings(dict(height_above_bed_m=0,
                                                         height_m=2, bed_height_m=1, pitch_deg=0)), (0, 0))

    def test_missing_measurements_never_invent_height_or_pitch(self):
        for settings in ({}, {"height_above_bed_m": "1"}, {"pitch_deg": "0"},
                         {"height_m": "1.2", "pitch_deg": 0},
                         {"bed_height_m": "0.5", "pitch_deg": 0}):
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, "请填写"):
                mount_values_from_settings(settings)
        for pitch in (None, "", " "):
            with self.assertRaisesRegex(ValueError, "倾角"):
                mount_values_from_settings(dict(height_above_bed_m=1, pitch_deg=pitch))

    def test_nan_infinity_bad_types_and_units_are_rejected(self):
        for key in ("height_above_bed_m", "pitch_deg", "height_m", "bed_height_m"):
            for value in ("NaN", "sNaN", "Infinity", math.nan, math.inf,
                          -math.inf, True, [], {}, "1.2m", "bad"):
                settings = (dict(height_above_bed_m=1, pitch_deg=0) if key in
                            ("height_above_bed_m", "pitch_deg") else
                            dict(height_m=1.2, bed_height_m=0.5, pitch_deg=0))
                settings[key] = value
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    mount_values_from_settings(settings)

    def test_original_ranges_checked_before_rounding(self):
        for changes in ({"height_above_bed_m": "-0.001"}, {"height_above_bed_m": "3.001"},
                        {"pitch_deg": "-0.1"}, {"pitch_deg": "80.1"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                mount_values_from_settings(dict(height_above_bed_m=1, pitch_deg=0) | changes)
        for floor, bed in (("0.5", "0.6"), ("4", "0.5"), ("-1", "0"), ("1", "-1")):
            with self.subTest(floor=floor, bed=bed), self.assertRaises(ValueError):
                mount_values_from_settings(dict(height_m=floor, bed_height_m=bed, pitch_deg=0))

    def test_invalid_direct_height_does_not_fall_back(self):
        with self.assertRaises(ValueError):
            mount_values_from_settings(dict(height_above_bed_m="bad", height_m=1,
                                            bed_height_m=0.5, pitch_deg=0))

    def test_decimal_subtraction_keeps_rounding_boundary(self):
        self.assertEqual(mount_values_from_settings(dict(height_m="1.205", bed_height_m="0.2", pitch_deg="0")),
                         (101, 0))
        for settings in (None, [], "settings"):
            with self.assertRaises(ValueError):
                mount_values_from_settings(settings)


class MountCommandTests(unittest.TestCase):
    def test_exact_wire_commands_without_line_terminators(self):
        self.assertEqual(build_get_command(7), "sleepcfg get 7")
        self.assertEqual(build_mount_command(65, 30, 8), "sleepcfg mount 65 30 8")
        self.assertEqual(build_off_command(9), "sleepcfg off 9")
        self.assertEqual(build_mount_command(0, 0, 1), "sleepcfg mount 0 0 1")
        self.assertEqual(build_mount_command(300, 80, 2147483647),
                         "sleepcfg mount 300 80 2147483647")

    def test_id_zero_cannot_be_sent(self):
        for request in (0, -1, 2147483648, True, 1.0, "1"):
            for build in (build_get_command, build_off_command,
                          lambda request: build_mount_command(100, 30, request)):
                with self.subTest(request=request), self.assertRaises(ValueError):
                    build(request)
        for height, pitch in ((-1, 0), (301, 0), (0, -1), (0, 81), (True, 0), (0, 1.0)):
            with self.assertRaises(ValueError):
                build_mount_command(height, pitch, 1)


if __name__ == "__main__":
    unittest.main()
