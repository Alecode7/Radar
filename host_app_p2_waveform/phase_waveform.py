from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

try:
    from .heart_rate import HeartRawSample
except ImportError:  # Allows running modules from the host_app directory.
    from heart_rate import HeartRawSample


@dataclass(frozen=True)
class PhaseWaveformPoint:
    timestamp: float
    frame: int
    segment: int
    target_bin: int
    antenna: int
    sample_rate_hz: int
    real: int
    imag: int
    raw_phase: float
    unwrapped_phase: float


@dataclass(frozen=True)
class ProcessedPhaseWaveformPoint:
    timestamp: float
    segment: int
    target_bin: int
    antenna: int
    real: float
    imag: float
    raw_phase: float
    detrended_phase: float
    breath_wave: float
    heart_wave: float


@dataclass(frozen=True)
class PhaseWaveformSnapshot:
    points: tuple[ProcessedPhaseWaveformPoint, ...]
    status: str
    latest_bin: int | None
    latest_antenna: int | None
    sample_rate_hz: float
    segment_duration_s: float


class PhaseWaveformProcessor:
    """Build display-only IQ, phase, respiration and heartbeat waveforms."""

    def __init__(self, *, history_seconds: float = 8.0 * 60.0 * 60.0) -> None:
        self.history_seconds = max(float(history_seconds), 30.0)
        max_points = max(4000, int(math.ceil(self.history_seconds * 6.0)))
        self.points: deque[PhaseWaveformPoint] = deque(maxlen=max_points)
        self.antenna: int | None = None
        self._segment = 0
        self._segment_open = False
        self._active_antenna: int | None = None
        self._last_bin: int | None = None
        self._last_frame: int | None = None
        self._last_timestamp: float | None = None
        self._last_raw_phase: float | None = None
        self._last_unwrapped_phase: float | None = None
        self._last_event = ""
        self.status = "等待在床HRRAW数据"

    def clear(self, reason: str = "波形已清空") -> None:
        self.points.clear()
        self._segment = 0
        self._clear_segment_state()
        self._last_event = ""
        self.status = reason

    def set_antenna(self, antenna: int | None) -> None:
        normalized = None if antenna is None else max(0, min(int(antenna), 2))
        if normalized == self.antenna:
            return
        self.antenna = normalized
        self.clear("天线已切换，重新采集")

    def pause(self, reason: str) -> None:
        self._break_segment(reason)

    def add_sample(self, sample: HeartRawSample) -> PhaseWaveformPoint | None:
        timestamp = float(sample.timestamp)
        self._prune(timestamp)

        if not sample.valid:
            self._break_segment("IQ数据无效，等待恢复")
            return None
        if not sample.in_bed:
            self._break_segment("等待在床HRRAW数据")
            return None
        if sample.active:
            self._break_segment("动作干扰，波形已分段")
            return None

        sample_rate = max(int(sample.sample_rate_hz), 1)
        gap_limit = max(0.8, 4.0 / sample_rate)
        frame_limit = max(3, int(round(sample_rate * gap_limit)))
        discontinuity = (
            self._segment_open
            and self._last_timestamp is not None
            and (
                timestamp <= self._last_timestamp
                or timestamp - self._last_timestamp > gap_limit
                or (
                    self._last_frame is not None
                    and (sample.frame <= self._last_frame or sample.frame - self._last_frame > frame_limit)
                )
            )
        )
        if discontinuity:
            self._break_segment("HRRAW数据间隔过大，波形已分段")
        if self._segment_open and self._last_bin != sample.target_bin:
            previous_bin = self._last_bin
            self._break_segment(f"距离门{previous_bin}→{sample.target_bin}，波形已分段")

        if not self._segment_open:
            self._segment_open = True
            self._active_antenna = self._select_antenna(sample)
            self._last_bin = sample.target_bin

        antenna = self._active_antenna if self._active_antenna is not None else 0
        real, imag = sample.antenna_iq[antenna]
        if real == 0 and imag == 0:
            self._break_segment("选中天线IQ为零，等待恢复")
            return None

        raw_phase = math.atan2(imag, real)
        if self._last_raw_phase is None or self._last_unwrapped_phase is None:
            unwrapped_phase = raw_phase
        else:
            delta = raw_phase - self._last_raw_phase
            if delta > math.pi:
                delta -= 2.0 * math.pi
            elif delta < -math.pi:
                delta += 2.0 * math.pi
            unwrapped_phase = self._last_unwrapped_phase + delta

        point = PhaseWaveformPoint(
            timestamp=timestamp,
            frame=sample.frame,
            segment=self._segment,
            target_bin=sample.target_bin,
            antenna=antenna,
            sample_rate_hz=sample_rate,
            real=real,
            imag=imag,
            raw_phase=raw_phase,
            unwrapped_phase=unwrapped_phase,
        )
        self.points.append(point)
        self._last_bin = sample.target_bin
        self._last_frame = sample.frame
        self._last_timestamp = timestamp
        self._last_raw_phase = raw_phase
        self._last_unwrapped_phase = unwrapped_phase
        self.status = (
            f"实时采集中 · {self._last_event}"
            if self._last_event
            else "实时采集中"
        )
        return point

    def history_bounds(self) -> tuple[float, float] | None:
        if not self.points:
            return None
        return self.points[0].timestamp, self.points[-1].timestamp

    def snapshot(
        self,
        window_seconds: float,
        end_timestamp: float | None = None,
    ) -> PhaseWaveformSnapshot:
        window = max(float(window_seconds), 5.0)
        if not self.points:
            return PhaseWaveformSnapshot((), self.status, None, None, 0.0, 0.0)

        latest_time = self.points[-1].timestamp
        end_time = latest_time if end_timestamp is None else min(float(end_timestamp), latest_time)
        start_time = end_time - window
        selected = [
            point
            for point in self.points
            if start_time <= point.timestamp <= end_time
        ]
        if not selected:
            return PhaseWaveformSnapshot(
                (),
                "所选时间段无有效波形",
                None,
                None,
                0.0,
                0.0,
            )
        segment_groups: dict[int, list[PhaseWaveformPoint]] = {}
        for point in selected:
            segment_groups.setdefault(point.segment, []).append(point)
        processed: list[ProcessedPhaseWaveformPoint] = []
        for segment_points in segment_groups.values():
            processed.extend(self._process_segment(segment_points))

        latest = selected[-1]
        latest_segment = [point for point in selected if point.segment == latest.segment]
        duration = (
            latest_segment[-1].timestamp - latest_segment[0].timestamp
            if len(latest_segment) >= 2
            else 0.0
        )
        sample_rate = self._sample_rate(latest_segment)
        return PhaseWaveformSnapshot(
            tuple(processed),
            self.status,
            latest.target_bin,
            latest.antenna,
            sample_rate,
            duration,
        )

    def _select_antenna(self, sample: HeartRawSample) -> int:
        if self.antenna is not None:
            return self.antenna
        powers = [real * real + imag * imag for real, imag in sample.antenna_iq]
        return max(range(len(powers)), key=powers.__getitem__)

    def _break_segment(self, reason: str) -> None:
        if self._segment_open:
            self._segment += 1
        self._clear_segment_state()
        self._last_event = reason
        self.status = reason

    def _clear_segment_state(self) -> None:
        self._segment_open = False
        self._active_antenna = None
        self._last_bin = None
        self._last_frame = None
        self._last_timestamp = None
        self._last_raw_phase = None
        self._last_unwrapped_phase = None

    def _prune(self, timestamp: float) -> None:
        cutoff = timestamp - self.history_seconds
        while self.points and self.points[0].timestamp < cutoff:
            self.points.popleft()

    @classmethod
    def _process_segment(
        cls, points: list[PhaseWaveformPoint]
    ) -> list[ProcessedPhaseWaveformPoint]:
        if not points:
            return []
        timestamps = [point.timestamp for point in points]
        unwrapped = [point.unwrapped_phase for point in points]
        detrended = cls._detrend(unwrapped, timestamps)
        sample_rate = cls._sample_rate(points)

        short_width = max(3, int(round(sample_rate * 1.2)))
        long_width = max(short_width + 2, int(round(sample_rate * 8.0)))
        smoothed = cls._moving_average(detrended, short_width)
        baseline = cls._moving_average(smoothed, long_width)
        breath = [value - base for value, base in zip(smoothed, baseline)]

        heart_baseline = cls._moving_average(detrended, max(3, int(round(sample_rate * 1.5))))
        heart = [value - base for value, base in zip(detrended, heart_baseline)]

        return [
            ProcessedPhaseWaveformPoint(
                timestamp=point.timestamp,
                segment=point.segment,
                target_bin=point.target_bin,
                antenna=point.antenna,
                real=float(point.real),
                imag=float(point.imag),
                raw_phase=point.raw_phase,
                detrended_phase=detrended[index],
                breath_wave=breath[index],
                heart_wave=heart[index],
            )
            for index, point in enumerate(points)
        ]

    @staticmethod
    def _sample_rate(points: list[PhaseWaveformPoint]) -> float:
        if len(points) < 2:
            return float(points[-1].sample_rate_hz) if points else 0.0
        duration = points[-1].timestamp - points[0].timestamp
        if duration <= 0.0:
            return float(points[-1].sample_rate_hz)
        return (len(points) - 1) / duration

    @staticmethod
    def _detrend(values: list[float], timestamps: list[float]) -> list[float]:
        if len(values) < 3:
            center = values[0] if values else 0.0
            return [value - center for value in values]
        relative = [timestamp - timestamps[0] for timestamp in timestamps]
        x_mean = sum(relative) / len(relative)
        y_mean = sum(values) / len(values)
        denominator = sum((value - x_mean) ** 2 for value in relative)
        slope = 0.0
        if denominator > 0.0:
            slope = sum(
                (timestamp - x_mean) * (value - y_mean)
                for timestamp, value in zip(relative, values)
            ) / denominator
        return [
            value - (y_mean + slope * (timestamp - x_mean))
            for timestamp, value in zip(relative, values)
        ]

    @staticmethod
    def _moving_average(values: list[float], width: int) -> list[float]:
        if not values:
            return []
        width = max(int(width), 1)
        half = width // 2
        prefix = [0.0]
        for value in values:
            prefix.append(prefix[-1] + value)
        output = []
        for index in range(len(values)):
            left = max(0, index - half)
            right = min(len(values), index + half + 1)
            output.append((prefix[right] - prefix[left]) / (right - left))
        return output
