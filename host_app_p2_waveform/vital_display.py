"""Optional display filter. Never use its output for recording or estimation."""
from __future__ import annotations

import math


class DisplaySmoother:
    """Confirm large steps twice; ease only on new valid observations.

    There is no timer-driven interpolation, imputation, or indefinite hold.
    A missing/invalid sample resets the filter; a held estimator result does
    not count as a new observation and does not extend the freshness limit.
    """

    def __init__(self, *, jump, tolerance, max_step, ttl):
        self.jump = jump
        self.tolerance = tolerance
        self.max_step = max_step
        self.ttl = ttl
        self.reset()

    def reset(self):
        self._value = None
        self._at = None
        self._pending = None
        self._pending_count = 0
        self.state = "等待有效数据"

    def value(self, now):
        if self._at is not None and not 0 <= now - self._at <= self.ttl:
            self.reset()
        return int(math.floor(self._value + 0.5)) if self._value is not None else None

    def observe(self, raw, now, *, fresh=True):
        self.value(now)
        if raw is None or not math.isfinite(raw) or raw <= 0:
            self.reset()
            return None
        if not fresh:
            self._pending = None
            self._pending_count = 0
            self.state = "沿用旧估计，等待更新" if self._value is not None else "等待新估计"
            return self.value(now)
        if self._at is not None and now <= self._at:
            return self.value(now)
        if self._value is None:
            self._value, self._at = float(raw), now
            self.state = "平稳显示"
            return self.value(now)
        delta = raw - self._value
        if abs(delta) > self.jump:
            consistent = (self._pending is not None
                          and abs(raw - self._pending) <= self.tolerance
                          and (self._pending - self._value) * delta > 0)
            self._pending_count = self._pending_count + 1 if consistent else 1
            self._pending = raw
            if self._pending_count < 2:
                self.state = "突变待下一次确认"
                return self.value(now)
        else:
            self._pending, self._pending_count = None, 0
        step = max(-self.max_step, min(self.max_step, 0.5 * delta))
        self._value += step
        self._at = now
        self.state = "缓慢跟随变化" if abs(delta) > 1 else "平稳显示"
        return self.value(now)


def breath_smoother():
    return DisplaySmoother(jump=3, tolerance=2, max_step=1, ttl=5)


def heart_smoother():
    return DisplaySmoother(jump=8, tolerance=5, max_step=3, ttl=10)
