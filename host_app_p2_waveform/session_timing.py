"""Keep observed session time distinct from nominal firmware frame time."""
from dataclasses import dataclass
from datetime import datetime
import math


@dataclass(frozen=True)
class SessionTiming:
    seconds: float | None
    frame_seconds: float
    mismatch: bool
    notice: str


def session_timing(entered: datetime | None, exited: datetime | None,
                   last_status_at: float | None, frames: int) -> SessionTiming:
    nominal = max(int(frames), 0) / 5.0
    if entered is None or (exited is None and last_status_at is None):
        return SessionTiming(None, nominal, False, "缺少起止时间戳，帧数换算仅供参考")
    end = exited.timestamp() if exited is not None else float(last_status_at)
    seconds = end - entered.timestamp()
    if not math.isfinite(seconds) or seconds < 0:
        return SessionTiming(None, nominal, True, "起止时间戳异常，不能确认时长；暂停睡眠评分")
    mismatch = abs(seconds - nominal) > max(5.0, seconds * 0.05)
    notice = "在床时长按状态接收时间戳计算；帧数换算为参考，不保证采样零丢失"
    if mismatch:
        notice += f"；帧计时约{nominal:.1f}秒，与时间戳相差{abs(seconds-nominal):.1f}秒，分项时长仅作帧计时参考，暂停睡眠评分"
    return SessionTiming(seconds, nominal, mismatch, notice)


def format_seconds(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, rest = divmod(rest, 60)
    return (f"{hours}时{minutes}分{rest}秒" if hours else
            f"{minutes}分{rest}秒" if minutes else f"{rest}秒")
