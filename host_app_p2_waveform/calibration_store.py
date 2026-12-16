"""Acknowledgement-driven V6 calibration operations; no device access here."""
from __future__ import annotations

import re


EXPECTED_RAW = "2dfced047efbe506dffdff07000800000010c93c"
EXPECTED_PAIRS = ((-979, 1261), (-1154, 1765), (545, -2047))
EXPECTED_WORDS = (0x04EDFC2D, 0x06E5FB7E, 0xF8010221)
SAVE_COMMAND = "mmwc ant calib_store_original"
DIAG_COMMAND = "mmwc ant calib_diag"
GET_COMMAND = "mmwc ant calib_get"
SAVE_STEPS = (
    ("mmwc stop", "停止采集"),
    (SAVE_COMMAND, "保存到模块"),
    (DIAG_COMMAND, "核对存储记录"),
    (GET_COMMAND, "核对当前参数"),
)
READ_STEPS = ((DIAG_COMMAND, "读取存储记录"), (GET_COMMAND, "核对当前参数"))
PAIR_RE = re.compile(r"(-?\d+)\s*\+\s*(-?\d+)j")
ERROR_RE = re.compile(r"command\s+(?:failed|failure|fail|error|not\s+found)|unknown\s+command|not\s+supported", re.I)


def normalize_line(line: str) -> str:
    line = line.strip()
    while line.startswith("psic:/$"):
        line = line[len("psic:/$"):].strip()
    return line


def fields(line: str) -> dict[str, str]:
    return dict(re.findall(r"\b([A-Z][A-Z0-9_]*)=([^\s]+)", line))


class CalibrationFlow:
    """Wait for each command echo AND validated response before advancing.

    Old generic Success lines cannot advance a new command. The firmware has
    no transaction IDs, so the UI must serialize this flow with other writers.
    Finishing a query confirms current Flash/RAM, not that a power cycle occurred.
    """

    def __init__(self, *, save: bool):
        self.save = save
        self.steps = SAVE_STEPS if save else READ_STEPS
        self.index = 0
        self.active = True
        self.success = False
        self.message = ""
        self._reset_evidence()

    @property
    def command(self) -> str:
        return self.steps[self.index][0]

    @property
    def progress(self) -> str:
        return f"{self.index + 1}/{len(self.steps)} {self.steps[self.index][1]}…"

    def _reset_evidence(self) -> None:
        self.echoed = False
        self.action_ok = False
        self.apply_ok = False
        self.diag_ok = False
        self.raw_ok = False
        self.flash_ok = False
        self.diag_end = False
        self.ram_seen: set[int] = set()
        self.get_ok = False

    def fail(self, reason: str) -> None:
        self.active = False
        self.success = False
        self.message = "未确认保存成功：" + reason if self.save else "校验未通过：" + reason

    def timeout(self) -> None:
        self.fail("等待设备回包超时，请检查V6固件或连接后再读取校验")

    def feed(self, line: str) -> bool:
        """Return True only if the state/progress or final result changed."""
        if not self.active:
            return False
        line = normalize_line(line)
        if line.startswith("FW_VERIFY_VERSION=") or "Welcome to use POSSUMIC" in line:
            self.fail("操作期间设备重新启动，请重新读取校验")
            return True
        if line == self.command:
            self.echoed = True
            return False
        if not self.echoed:
            return False
        if "CALIB_STORE ERROR=" in line:
            error = fields(line).get("ERROR", "")
            reasons = {
                "RUNNING": "雷达未停止，保存被设备拒绝",
                "EXISTING_RECORD_DIFFERENT": "已有其他校准记录，设备未覆盖",
                "FLASH_LAYOUT": "当前设备与本次目标模块不符",
                "FLASH_INFO": "设备无法确认存储器信息",
                "WRITE": "设备报告写入失败，请保留日志并读取校验",
                "READBACK_VERIFY": "写后读回不一致，请保留日志",
            }
            self.fail(reasons.get(error, "设备拒绝操作，请查看接收日志"))
            return True
        if ERROR_RE.search(line) or line.startswith("ERR:"):
            self.fail("命令失败或不受支持；保存功能需要V6固件")
            return True
        data = fields(line)
        if self.command == SAVE_COMMAND:
            if line.startswith("CALIB_STORE ACTION="):
                self.action_ok = (data.get("ACTION") in ("SAVE_ORIGINAL", "ALREADY_SAVED")
                                  and data.get("ID") == "10" and data.get("LEN") == "20"
                                  and data.get("VERIFY") == "OK")
            elif line.startswith("CALIB_STORE APPLY_RET="):
                self.apply_ok = data.get("APPLY_RET") == "0"
                if not self.apply_ok:
                    self.fail("参数可能已写入，但运行应用失败；请保留日志并重启后校验")
                    return True
        elif self.command == DIAG_COMMAND:
            if line.startswith("CALIB_DIAG "):
                self.diag_ok = (data.get("ID") == "10" and data.get("LEN") == "20"
                                and data.get("EXPECTED") == "20" and data.get("STATE") == "LENGTH_OK")
            elif line.startswith("CALIB_RAW "):
                self.raw_ok = data.get("BYTES") == "20" and data.get("HEX", "").lower() == EXPECTED_RAW
            elif line.startswith("CALIB_FLASH "):
                self.flash_ok = (data.get("SIZE_RET") == "0" and data.get("BLOCK_RET") == "0"
                                 and data.get("SIZE", "").lower() == "0x00080000"
                                 and data.get("BLOCK", "").lower() == "0x00001000")
            elif line.startswith("CALIB_RAM "):
                try:
                    ant = int(data["ANT"])
                    pair = (int(data["RE"]), int(data["IM"]))
                    word = int(data["WORD"], 16)
                    if ant not in range(3) or pair != EXPECTED_PAIRS[ant] or word != EXPECTED_WORDS[ant]:
                        self.fail("设备回传参数与原板参数不一致")
                        return True
                    self.ram_seen.add(ant)
                except (KeyError, ValueError):
                    self.fail("设备参数回包不完整")
                    return True
            elif line.startswith("CALIB_DIAG_END "):
                self.diag_end = data.get("READ_ONLY") == "1"
        elif self.command == GET_COMMAND:
            pairs = PAIR_RE.findall(line)
            if pairs:
                self.get_ok = tuple((int(a), int(b)) for a, b in pairs[:3]) == EXPECTED_PAIRS
        if line != "Command Success":
            return False
        valid = {
            "mmwc stop": True,
            SAVE_COMMAND: self.action_ok and self.apply_ok,
            DIAG_COMMAND: (self.diag_ok and self.raw_ok and self.flash_ok
                           and self.diag_end and self.ram_seen == {0, 1, 2}),
            GET_COMMAND: self.get_ok,
        }[self.command]
        if not valid:
            self.fail("设备未完整确认原板参数；请检查V6固件及接收日志")
            return True
        if self.index + 1 < len(self.steps):
            self.index += 1
            self._reset_evidence()
        else:
            self.active = False
            self.success = True
            self.message = ("已保存并读回一致；断电重启后点“校验保存结果”"
                            if self.save else "Flash与当前参数一致；若已断电重启，即已通过保持校验")
        return True
