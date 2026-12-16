"""Durable monitoring-session records, independent of BED sessions and the UI.

Only the standard library and the existing, hardware-free parsers module are used.
Every CSV row is flushed and fsynced before returning. Memory usage is constant.

summary() counts status rows, never events or firmware cumulative counters.
first/last are epoch seconds (None without samples). br_sum/br_avg use positive
BR with BED=1 and BV=1; hr_sum/hr_avg use positive HR with BED=1 and a known age
in [0, 10] seconds. Averages are None without qualifying samples. The separate
breath_valid_samples counter counts the BV flag on all rows, including BED=0.

Intervals use the previous status for at most expected_interval_s (metadata,
default 1 second, capped at 5); the remaining interval is unknown. The final
sample has no dwell until another sample arrives. Neither events nor finish/
close extend observations. This is a sampling convention, not proof of sleep.
Timestamps must be finite and status rows must arrive in nondecreasing order.
An instance may be started again after finish/close; its previous files persist.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, fields
from datetime import date, datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Callable

if __package__:
    from .parsers import SleepStatus, parse_sleep_line
else:
    from parsers import SleepStatus, parse_sleep_line


_STATUS_FIELDS = tuple(item.name for item in fields(SleepStatus) if item.name != "raw")
CSV_FIELDS = (
    "row_type", "timestamp", "local_time", "event",
    *_STATUS_FIELDS, "heart_rate", "heart_age_s", "hr_valid", "raw_json",
)


def _timestamp(value: float) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("timestamp must be finite")
    # Check platform-local datetime support before writing anything.
    datetime.fromtimestamp(value)
    return value


def _local_time(value: float | None) -> str:
    return (
        datetime.fromtimestamp(value).isoformat(timespec="microseconds")
        if value is not None else "无样本"
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)


class OvernightRecorder:
    """One durable CSV, JSON sidecar and optional report per monitoring session.

    The JSON sidecar is csv_path.with_suffix(".json"). Caller metadata is nested
    under metadata; recorder timing and the actual dwell cap are stored separately.
    expected_interval_s is read only at start.
    Writes after finish/close raise RuntimeError; finish itself is idempotent.
    I/O failures propagate and latch write_error, blocking later sample writes;
    any subsequent report explicitly warns that the record is incomplete.
    close() never generates a report or marks the session as finished.
    A subsequent explicit finish may still report the samples already recorded.
    """

    def __init__(self, log_dir: Path, clock: Callable[[], float] = time.time):
        self.log_dir = Path(log_dir)
        self._clock = clock
        self._csv_path: Path | None = None
        self._file = None
        self._writer = None
        self._report_path: Path | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._metadata: dict = {}
        self._write_error: str | None = None
        self._dwell_cap_s = 1.0
        self._previous: tuple[bool, bool, bool] | None = None
        self._reset_stats()

    def _reset_stats(self) -> None:
        self._stats = {
            "count": 0, "first": None, "last": None,
            "bed_samples": 0, "breath_valid_samples": 0,
            "breath_output_samples": 0, "hr_samples": 0, "gaps_gt10": 0,
            "algorithm_bed_entries": 0, "algorithm_bed_exits": 0,
            "active_samples": 0, "turn_event_samples": 0,
            "br_samples": 0, "br_sum": 0, "hr_sum": 0,
            "observed_s": 0.0, "unknown_s": 0.0,
            "bed_observed_s": 0.0, "breath_valid_observed_s": 0.0,
            "active_observed_s": 0.0,
        }

    @property
    def csv_path(self) -> Path | None:
        return self._csv_path

    def _now(self, timestamp: float | None) -> float:
        return _timestamp(self._clock() if timestamp is None else timestamp)

    def _require_open(self) -> None:
        if self._file is None:
            raise RuntimeError("start an open monitoring session before writing")
        if self._write_error is not None:
            raise RuntimeError(f"recording stopped after a write failure: {self._write_error}")

    def _save_metadata(self) -> None:
        document = _json({
            "schema_version": 1,
            "csv_file": self._csv_path.name,
            "started_at": self._started_at,
            "finished_at": self._finished_at,
            "dwell_cap_s": self._dwell_cap_s,
            "write_error": self._write_error,
            "metadata": self._metadata,
        })
        try:
            with self._csv_path.with_suffix(".json").open("w", encoding="utf-8") as stream:
                stream.write(document + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            self._write_error = f"{type(exc).__name__}: {exc}"
            raise

    def _write_row(self, row: dict) -> None:
        self._require_open()
        try:
            self._writer.writerow(row)
            self._file.flush()
            os.fsync(self._file.fileno())
        except Exception as exc:
            # A partial row may have reached disk. Do not silently accept later
            # samples, or claim the failed row in the acknowledged statistics.
            self._write_error = f"{type(exc).__name__}: {exc}"
            raise

    def start(self, metadata: dict, timestamp: float | None = None) -> None:
        if self._file is not None:
            raise RuntimeError("a monitoring session is already open")
        started_at = self._now(timestamp)
        # Validate and detach metadata before creating a file.
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dict")
        copied_metadata = json.loads(_json(metadata))
        interval = float(copied_metadata.get("expected_interval_s", 1.0))
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("expected_interval_s must be finite and positive")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        candidate = datetime.fromtimestamp(started_at)
        while True:
            path = self.log_dir / f"mrs6130_night_{candidate:%Y%m%d_%H%M%S_%f}.csv"
            if (
                path.with_suffix(".json").exists()
                or path.with_name(path.stem + "_report.txt").exists()
            ):
                candidate += timedelta(microseconds=1)
                continue
            try:
                stream = path.open("x", encoding="utf-8-sig", newline="")
                break
            except FileExistsError:
                candidate += timedelta(microseconds=1)
        self._csv_path = path
        self._file = stream
        self._writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        self._started_at = started_at
        self._finished_at = None
        self._report_path = None
        self._metadata = copied_metadata
        self._write_error = None
        self._dwell_cap_s = min(interval, 5.0)
        self._previous = None
        self._reset_stats()
        try:
            self._writer.writeheader()
            self.add_event("monitoring_started", started_at)
            self._save_metadata()
        except Exception:
            self.close()
            raise

    def add_status(
        self, status: SleepStatus, timestamp: float,
        heart_rate: int = 0, heart_age_s: float | None = None,
    ) -> None:
        self._require_open()
        stamp = _timestamp(timestamp)
        previous_time = self._stats["last"]
        if previous_time is not None and stamp < previous_time:
            raise ValueError("status timestamps must be nondecreasing")
        age = None if heart_age_s is None else float(heart_age_s)
        hr_valid = (
            status.in_bed and heart_rate > 0 and age is not None
            and math.isfinite(age) and 0 <= age <= 10
        )
        data = asdict(status)
        raw_json = json.dumps(
            data.pop("raw"), ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        )
        row = {
            **data, "row_type": "status", "timestamp": stamp,
            "local_time": _local_time(stamp),
            "heart_rate": heart_rate, "heart_age_s": age,
            "hr_valid": int(hr_valid), "raw_json": raw_json,
        }
        self._write_row(row)

        stats = self._stats
        if previous_time is not None:
            delta = stamp - previous_time
            dwell = min(delta, self._dwell_cap_s)
            stats["observed_s"] += dwell
            stats["unknown_s"] += delta - dwell
            stats["gaps_gt10"] += int(delta > 10)
            bed, valid_breath, active = self._previous
            stats["bed_observed_s"] += dwell * bed
            stats["breath_valid_observed_s"] += dwell * valid_breath
            stats["active_observed_s"] += dwell * active
        else:
            stats["first"] = stamp
        was_in_bed = self._previous[0] if self._previous is not None else False
        stats["algorithm_bed_entries"] += int(status.in_bed and not was_in_bed)
        stats["algorithm_bed_exits"] += int(was_in_bed and not status.in_bed)
        stats["count"] += 1
        stats["last"] = stamp
        stats["bed_samples"] += int(status.in_bed)
        stats["active_samples"] += int(status.is_active)
        stats["turn_event_samples"] += int(status.turn_event)
        stats["breath_valid_samples"] += int(status.breath_valid)
        stats["breath_output_samples"] += int(status.breath_rate > 0)
        if status.in_bed and status.breath_valid and status.breath_rate > 0:
            stats["br_samples"] += 1
            stats["br_sum"] += status.breath_rate
        if hr_valid:
            stats["hr_samples"] += 1
            stats["hr_sum"] += heart_rate
        self._previous = (status.in_bed, status.breath_valid, status.is_active)

    def add_event(self, label: str, timestamp: float | None = None) -> None:
        self._require_open()
        stamp = self._now(timestamp)
        self._write_row({
            "row_type": "event", "timestamp": stamp,
            "local_time": _local_time(stamp), "event": label,
        })

    def set_metadata(self, key: str, value: object) -> None:
        self._require_open()
        if not isinstance(key, str):
            raise TypeError("metadata key must be a string")
        updated = json.loads(_json({**self._metadata, key: value}))
        previous = self._metadata
        self._metadata = updated
        try:
            self._save_metadata()
        except Exception:
            self._metadata = previous
            raise

    def summary(self) -> dict:
        result = dict(self._stats)
        result["span_s"] = (
            result["last"] - result["first"] if result["count"] else 0.0
        )
        result["dwell_cap_s"] = self._dwell_cap_s
        result["write_error"] = self._write_error
        result["br_avg"] = (
            result["br_sum"] / result["br_samples"] if result["br_samples"] else None
        )
        result["hr_avg"] = (
            result["hr_sum"] / result["hr_samples"] if result["hr_samples"] else None
        )
        return result

    def _report(self) -> str:
        s = self.summary()
        br = f'{s["br_avg"]:.1f} 次/分' if s["br_avg"] is not None else "无有效样本"
        hr = f'{s["hr_avg"]:.1f} 次/分' if s["hr_avg"] is not None else "无新鲜有效样本"
        return "\n".join([
            "MRS6130 整夜监测报告（仅已记录范围）",
            (
                f"警告：发生写入故障，记录不完整：{self._write_error}。"
                "统计仅含已确认写入的状态行；故障行可能部分落盘，请核查CSV。"
                if self._write_error else "写入状态：未检测到写入故障。"
            ),
            f"结构化记录：{self._csv_path.name}",
            f"监测启动：{_local_time(self._started_at)}",
            f"显式结束操作：{_local_time(self._finished_at)}",
            f'首个状态样本：{_local_time(s["first"])}',
            f'最后状态样本：{_local_time(s["last"])}',
            f'状态样本数：{s["count"]}（包括 BED=0 和多次 BED 进出）',
            f'首末样本跨度：{s["span_s"]:.3f} 秒（不是睡眠时长）',
            f'相邻样本可归属观察时长：{s["observed_s"]:.3f} 秒',
            f'样本间未观测/未知时长：{s["unknown_s"]:.3f} 秒',
            f'超过10秒的样本间隔数：{s["gaps_gt10"]}',
            f'单间隔归属上限：{s["dwell_cap_s"]:.3f} 秒',
            "归属规则：前一样本状态延续至下一样本，最多上述上限；超出部分未知。",
            "最后样本不追加时长；启动至首样本、末样本至结束均未观测，不计入上述时长。",
            f'算法在床样本：{s["bed_samples"]}/{s["count"]}',
            f'算法在床可归属观察时长：{s["bed_observed_s"]:.3f} 秒',
            f'算法 BED 进入观察次数：{s["algorithm_bed_entries"]}',
            f'算法 BED 离开观察次数：{s["algorithm_bed_exits"]}',
            "进入计数含首样本 BED=1；仅按已记录 BED 状态变化计数，断档中进出未知。",
            "上述为算法状态及采样估算，不代表实际上下床次数或真实睡眠时长。",
            f'算法活动样本：{s["active_samples"]}；翻身标志样本：{s["turn_event_samples"]}',
            "翻身标志样本数不等于实际翻身次数；不累加固件分段累计计数。",
            f'呼吸有效标志 BV=1 样本：{s["breath_valid_samples"]}',
            f'呼吸输出 BR>0 样本：{s["breath_output_samples"]}（可包含无效输出）',
            f'有效呼吸率样本（BED=1、BV=1 且 BR>0）：{s["br_samples"]}；均值：{br}',
            f'新鲜心率样本：{s["hr_samples"]}；均值：{hr}',
            "心率仅在 BED=1、HR>0 且已知数据年龄为0至10秒时参与统计；不是独立心搏计数。",
            "均值按样本计算，重复估计仍是重复样本，不作临床结论。",
            "本报告无法确认真实入睡、醒来或睡眠分期；未知区间不推断为睡眠或离床。",
            "监测元数据：",
            _json(self._metadata),
            "",
        ])

    def finish(self, timestamp: float | None = None) -> Path | None:
        if self._csv_path is None:
            return None
        if self._report_path is not None:
            return self._report_path
        if self._finished_at is None:
            stamp = self._now(timestamp)
            if self._file is not None and self._write_error is None:
                self.add_event("monitoring_finished", stamp)
            self._finished_at = stamp
        # Close the CSV even if persisting metadata/report subsequently fails.
        self.close()
        self._save_metadata()
        report_path = self._csv_path.with_name(self._csv_path.stem + "_report.txt")
        try:
            with report_path.open("w", encoding="utf-8-sig") as stream:
                stream.write(self._report())
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            self._write_error = f"{type(exc).__name__}: {exc}"
            raise
        self._report_path = report_path
        return report_path

    def close(self) -> None:
        if self._file is not None:
            stream = self._file
            self._file = None
            self._writer = None
            try:
                stream.flush()
                os.fsync(stream.fileno())
            except OSError as exc:
                self._write_error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                stream.close()


_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2}|\d{8})(?!\d)")
_LOG_LINE_RE = re.compile(
    r"^\s*\[(?:(?P<date>\d{4}-\d{2}-\d{2})[ T])?"
    r"(?P<time>\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?)\]\s*(?P<body>.*)$"
)
_PAYLOAD_RE = re.compile(
    r"^(?:CONTROL\s+(?:控制收←\s*)?)?(?P<payload>SLEEP\s+.*)$"
)


def _parse_date(text: str) -> date | None:
    match = _DATE_RE.search(text)
    if match:
        try:
            return date.fromisoformat(match[1])
        except ValueError:
            pass
    return None


def load_sleep_log(path: Path) -> list[tuple[float, str]]:
    """Load actual SLEEP payloads with local epoch timestamps, preserving order.

    Accepts [HH:MM:SS.mmm] CONTROL 控制收← SLEEP ..., direct CONTROL SLEEP or
    unchannelled SLEEP records, optionally with an ISO date inside the brackets.
    A dated ==== header takes precedence over the YYYYMMDD in the filename.
    Midnight rollover is a backwards clock jump exceeding 12 hours; smaller
    backwards jumps are skipped rather than silently inventing another day.
    All timestamped channels advance the clock, but only valid SLEEP rows are
    returned. Missing dates on otherwise valid rows raise ValueError instead
    of borrowing today's date or a file modification time.
    """
    path = Path(path)
    current_date = _parse_date(path.name)
    previous_clock: float | None = None
    result: list[tuple[float, str]] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if line.lstrip().startswith("===="):
                header_date = _parse_date(line)
                if header_date is not None:
                    current_date = header_date
                    previous_clock = None
                continue
            match = _LOG_LINE_RE.match(line)
            if match is None:
                continue
            try:
                time_text = match["time"]
                parsed_time = datetime.strptime(
                    time_text, "%H:%M:%S.%f" if "." in time_text else "%H:%M:%S",
                ).time()
            except ValueError:
                continue
            seconds = (
                parsed_time.hour * 3600 + parsed_time.minute * 60
                + parsed_time.second + parsed_time.microsecond / 1_000_000
            )
            if match["date"]:
                explicit_date = _parse_date(match["date"])
                if explicit_date is None:
                    continue
                current_date = explicit_date
                previous_clock = None
            if previous_clock is not None and seconds < previous_clock:
                if previous_clock - seconds > 12 * 3600:
                    if current_date is not None:
                        current_date += timedelta(days=1)
                else:
                    continue
            previous_clock = seconds
            payload_match = _PAYLOAD_RE.fullmatch(match["body"].strip())
            if payload_match is None:
                continue
            payload = payload_match["payload"]
            status = parse_sleep_line(payload)
            if status is None:
                continue
            # The existing parser is deliberately forgiving. Reject malformed
            # required values (e.g. BR=18.5) rather than replaying a partial int.
            tokens = dict(
                token.split("=", 1) for token in payload.split()[1:] if "=" in token
            )
            if any(
                re.fullmatch(r"[01]", tokens.get(key, "")) is None
                for key in ("P", "A", "BED", "BV")
            ) or re.fullmatch(r"\d+", tokens.get("BR", "")) is None:
                continue
            if current_date is None:
                raise ValueError(f"no local date in log header or filename: {path.name}")
            stamp = datetime.combine(current_date, parsed_time).timestamp()
            result.append((stamp, payload))
    return result
