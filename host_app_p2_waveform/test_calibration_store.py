import unittest
from calibration_store import (CalibrationFlow, DIAG_COMMAND, EXPECTED_PAIRS,
                               EXPECTED_RAW, EXPECTED_WORDS, GET_COMMAND, SAVE_COMMAND)


def diag_lines(*, raw=EXPECTED_RAW, state="LENGTH_OK", size="0x00080000"):
    return [
        f"CALIB_DIAG ID=10 LEN=20 EXPECTED=20 STATE={state}",
        f"CALIB_FLASH SIZE_RET=0 SIZE={size} BLOCK_RET=0 BLOCK=0x00001000",
        f"CALIB_RAW BYTES=20 HEX={raw}",
        *[f"CALIB_RAM ANT={i} RE={pair[0]} IM={pair[1]} WORD=0x{word:08x}"
          for i, (pair, word) in enumerate(zip(EXPECTED_PAIRS, EXPECTED_WORDS))],
        "CALIB_DIAG_END READ_ONLY=1",
    ]


def reply(flow, lines=(), *, echo=True):
    if echo:
        flow.feed("psic:/$ " + flow.command)
    for line in lines:
        flow.feed(line)
    flow.feed("Command Success")


def store_lines(action="SAVE_ORIGINAL", ret=0):
    return [f"CALIB_STORE ACTION={action} ID=10 LEN=20 VERIFY=OK",
            f"CALIB_STORE APPLY_RET={ret} REBOOT_VERIFY_REQUIRED=1"]


PAIRS_LINE = "-979 + 1261j, -1154 + 1765j, 545 + -2047j, 0 + 0j"


class CalibrationFlowTests(unittest.TestCase):
    def at_save(self):
        flow = CalibrationFlow(save=True)
        reply(flow)
        self.assertEqual(flow.command, SAVE_COMMAND)
        return flow

    def test_save_waits_for_each_ack_and_all_evidence(self):
        flow = CalibrationFlow(save=True)
        self.assertEqual(flow.command, "mmwc stop")
        reply(flow)
        self.assertEqual(flow.command, SAVE_COMMAND)
        reply(flow, store_lines())
        self.assertEqual(flow.command, DIAG_COMMAND)
        reply(flow, diag_lines())
        self.assertEqual(flow.command, GET_COMMAND)
        reply(flow, [PAIRS_LINE])
        self.assertTrue(flow.success)
        self.assertFalse(flow.active)
        self.assertIn("断电重启", flow.message)

    def test_query_is_read_only_and_does_not_claim_a_reboot(self):
        flow = CalibrationFlow(save=False)
        self.assertEqual([cmd for cmd, _ in flow.steps], [DIAG_COMMAND, GET_COMMAND])
        reply(flow, diag_lines())
        reply(flow, [PAIRS_LINE])
        self.assertTrue(flow.success)
        self.assertIn("若已断电重启", flow.message)

    def test_stale_success_before_echo_is_ignored(self):
        flow = self.at_save()
        reply(flow, store_lines(), echo=False)
        self.assertTrue(flow.active)
        self.assertEqual(flow.command, SAVE_COMMAND)

    def test_cache_and_generic_success_do_not_prove_persistence(self):
        flow = self.at_save()
        reply(flow, [PAIRS_LINE])
        self.assertFalse(flow.success)
        self.assertFalse(flow.active)

    def test_already_saved_is_valid(self):
        flow = self.at_save()
        reply(flow, store_lines("ALREADY_SAVED"))
        self.assertEqual(flow.command, DIAG_COMMAND)

    def test_apply_failure_reports_possible_persistence(self):
        flow = self.at_save()
        reply(flow, store_lines(ret=4))
        self.assertFalse(flow.active)
        self.assertIn("可能已写入", flow.message)

    def test_missing_apply_ack_rejected(self):
        flow = self.at_save()
        reply(flow, store_lines()[:1])
        self.assertFalse(flow.active)
        self.assertFalse(flow.success)

    def test_write_error_stops_before_queries(self):
        flow = self.at_save()
        reply(flow, ["CALIB_STORE ERROR=WRITE RET=-28"])
        self.assertFalse(flow.active)
        self.assertEqual(flow.command, SAVE_COMMAND)

    def test_unknown_firmware_command_rejected(self):
        flow = self.at_save()
        reply(flow, ["Command not found"])
        self.assertFalse(flow.active)
        self.assertIn("V6", flow.message)

    def test_different_existing_record_is_not_success(self):
        flow = self.at_save()
        reply(flow, ["CALIB_STORE ERROR=EXISTING_RECORD_DIFFERENT LEN=20 NO_WRITE=1"])
        self.assertIn("未覆盖", flow.message)
        self.assertFalse(flow.active)

    def test_wrong_record_payload_rejected(self):
        flow = CalibrationFlow(save=False)
        reply(flow, diag_lines(raw="00" * 20))
        self.assertFalse(flow.success)
        self.assertFalse(flow.active)

    def test_wrong_flash_layout_rejected(self):
        flow = CalibrationFlow(save=False)
        reply(flow, diag_lines(size="0x00100000"))
        self.assertFalse(flow.success)

    def test_missing_flash_record_rejected(self):
        flow = CalibrationFlow(save=False)
        reply(flow, diag_lines(state="ENTRY_NOT_FOUND"))
        self.assertFalse(flow.success)

    def test_incomplete_diagnostic_rejected(self):
        flow = CalibrationFlow(save=False)
        reply(flow, diag_lines()[:-1])
        self.assertFalse(flow.success)

    def test_wrong_ram_rejected(self):
        flow = CalibrationFlow(save=False)
        lines = diag_lines()
        lines[3] = "CALIB_RAM ANT=0 RE=1805 IM=1160 WORD=0x0488070d"
        reply(flow, lines)
        self.assertFalse(flow.active)

    def test_wrong_final_query_rejected(self):
        flow = CalibrationFlow(save=False)
        reply(flow, diag_lines())
        reply(flow, ["1805 + 1160j, 2048 + 1263j, 1973 + 914j"])
        self.assertFalse(flow.success)

    def test_timeout_never_advances_or_retries(self):
        flow = self.at_save()
        flow.timeout()
        self.assertFalse(flow.active)
        self.assertEqual(flow.command, SAVE_COMMAND)

    def test_device_reboot_aborts_even_before_command_echo(self):
        flow = self.at_save()
        flow.feed("FW_VERIFY_VERSION=UART_CALIB_STORE_20261029_V6")
        self.assertFalse(flow.active)
        self.assertIn("重新启动", flow.message)

    def test_prompt_prefix_and_unrelated_stream_lines(self):
        flow = CalibrationFlow(save=False)
        flow.feed("psic:/$ psic:/$ " + DIAG_COMMAND)
        flow.feed("SLEEP P=0 A=0 BED=0")
        for line in diag_lines():
            flow.feed("psic:/$ " + line)
        flow.feed("psic:/$ Command Success")
        self.assertEqual(flow.command, GET_COMMAND)


if __name__ == "__main__":
    unittest.main()
