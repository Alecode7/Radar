"""Pure helpers for the planned SLEEPCFG protocol; no I/O or app state.

Only a successful, correlated firmware response should become active config.
Parsed errors (including ID=0) describe readback, not an instruction to apply it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
import math
import re

if __package__:
    from .target_position import ReferenceZone, TargetPosition
else:
    from target_position import ReferenceZone, TargetPosition


_MAX_ID = 2147483647
_INTEGER = re.compile(r"[+-]?[0-9]+")
_FIELDS = frozenset((
    "ID", "RET", "ENABLED", "HEIGHT_CM", "PITCH_DEG", "FRAME",
    "XMIN", "XMAX", "YMIN", "YMAX", "ZMIN", "ZMAX",
))


def _require_int(value: int, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}必须是 {low} 到 {high} 之间的整数。")
    return value


@dataclass(frozen=True)
class MountConfig:
    """Height above the mattress in cm; positive pitch points downward.

    Bounds are firmware readback in ``frame`` and must not be transformed.
    Transform raw radar positions once, when drawing; preserve source priority.
    """

    enabled: bool
    height_cm: int
    pitch_deg: int
    x_min: int = -50
    x_max: int = 50
    y_min: int = 50
    y_max: int = 180
    z_min: int = -70
    z_max: int = 70

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("启用状态必须是布尔值。")
        _require_int(self.height_cm, 0, 300, "离床垫高度（厘米）")
        _require_int(self.pitch_deg, 0, 80, "向下倾角（度）")
        for axis in ("x", "y", "z"):
            low = _require_int(getattr(self, f"{axis}_min"), -32768, 32767, axis)
            high = _require_int(getattr(self, f"{axis}_max"), -32768, 32767, axis)
            if low >= high:
                raise ValueError(f"{axis} 轴最小边界必须小于最大边界。")

    @property
    def frame(self) -> str:
        return "BED" if self.enabled else "RADAR"

    @property
    def reference_zone(self) -> ReferenceZone:
        return ReferenceZone(self.x_min, self.x_max, self.y_min,
                             self.y_max, self.z_min, self.z_max)

    def transform_position(self, position: TargetPosition) -> TargetPosition:
        if not self.enabled:
            return position
        angle = math.radians(self.pitch_deg)
        cosine, sine = math.cos(angle), math.sin(angle)
        return replace(
            position,
            y_cm=position.y_cm * cosine + position.z_cm * sine,
            z_cm=self.height_cm - position.y_cm * sine + position.z_cm * cosine,
        )


@dataclass(frozen=True)
class MountResponse:
    request_id: int
    ret: int
    config: MountConfig


def _parse_int(text: str, low: int, high: int) -> int:
    if not _INTEGER.fullmatch(text):
        raise ValueError("Invalid integer")
    digits = text.lstrip("+-").lstrip("0") or "0"
    if len(digits) > len(str(max(abs(low), abs(high)))):
        raise ValueError("Integer out of range")
    value = int(("-" if text.startswith("-") else "") + digits)
    if not low <= value <= high:
        raise ValueError("Integer out of range")
    return value


def parse_mount_response(line: str) -> MountResponse | None:
    """Parse one complete response, failing closed on ambiguity.

    Field order/outer whitespace may vary. All fields are required, including
    on errors; duplicate/unknown fields and inconsistent FRAME are rejected.
    ID=0 is accepted only with RET=-1/-2/-3 and cannot correlate a command.
    """
    if not isinstance(line, str):
        return None
    text = line.strip()
    if "\n" in text or "\r" in text:
        return None
    tokens = text.split()
    if not tokens or tokens[0] != "SLEEPCFG":
        return None
    fields: dict[str, str] = {}
    for token in tokens[1:]:
        key, separator, value = token.partition("=")
        if (not separator or not value or "=" in value
                or key not in _FIELDS or key in fields):
            return None
        fields[key] = value
    if fields.keys() != _FIELDS:
        return None
    if fields["RET"] not in {"0", "-1", "-2", "-3"}:
        return None
    if fields["ENABLED"] not in {"0", "1"}:
        return None
    try:
        request_id = _parse_int(fields["ID"], 0, _MAX_ID)
        ret = int(fields["RET"])
        if request_id == 0 and ret == 0:
            return None
        config = MountConfig(
            enabled=fields["ENABLED"] == "1",
            height_cm=_parse_int(fields["HEIGHT_CM"], 0, 300),
            pitch_deg=_parse_int(fields["PITCH_DEG"], 0, 80),
            **{f"{axis}_{end}": _parse_int(fields[f"{axis.upper()}{end.upper()}"],
                                         -32768, 32767)
               for axis in ("x", "y", "z") for end in ("min", "max")},
        )
    except ValueError:
        return None
    if fields["FRAME"] != config.frame:
        return None
    return MountResponse(request_id, ret, config)


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _measurement(value: object, label: str) -> Decimal:
    if _blank(value):
        raise ValueError(f"请填写{label}；如果实测为零，请填写 0。")
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError(f"{label}请填写数字。")
    try:
        number = Decimal(str(value).strip())
    except (DecimalException, ValueError):
        raise ValueError(f"{label}请填写数字，例如 1.20；不要附带单位。") from None
    if not number.is_finite():
        raise ValueError(f"{label}必须是有限数字，不能填写 NaN 或无穷大。")
    return number


def mount_values_from_settings(settings: dict) -> tuple[int, int]:
    """Return integer cm/degrees, rounding nearest with decimal half-up.

    Explicit height_above_bed_m wins. Otherwise BOTH measured floor heights
    are required; height_m alone must never be interpreted as mattress height.
    Validate the original measurements before rounding, with no implicit pitch.
    """
    if not isinstance(settings, dict):
        raise ValueError("安装设置应包含实测高度和向下倾角。")
    direct = settings.get("height_above_bed_m")
    pitch = _measurement(settings.get("pitch_deg"), "向下倾角（度）")
    try:
        with localcontext() as context:
            if not _blank(direct):
                height = _measurement(direct, "雷达芯片离床垫表面的垂直高度（米）")
            else:
                floor = _measurement(settings.get("height_m"), "雷达芯片离地高度（米）")
                bed = _measurement(settings.get("bed_height_m"), "床垫表面离地高度（米）")
                if floor < 0 or bed < 0:
                    raise ValueError("离地高度不能小于 0，请填写实际测量值。")
                # Retain decimal precision through subtraction and cm conversion.
                context.prec = max(28, max(floor.adjusted(), bed.adjusted())
                                   - min(floor.as_tuple().exponent,
                                         bed.as_tuple().exponent) + 4)
                height = floor - bed
            if not Decimal(0) <= height <= Decimal(3):
                raise ValueError("雷达芯片离床垫表面的高度须为 0 到 3 米（0 到 300 厘米），请勿直接填写离地高度。")
            if not Decimal(0) <= pitch <= Decimal(80):
                raise ValueError("向下倾角须为 0 到 80 度，请填写实测角度；水平安装请填 0。")
            context.prec = max(context.prec, len(height.as_tuple().digits) + 4,
                               len(pitch.as_tuple().digits) + 4)
            return (int((height * 100).to_integral_value(rounding=ROUND_HALF_UP)),
                    int(pitch.to_integral_value(rounding=ROUND_HALF_UP)))
    except DecimalException:
        raise ValueError("高度或倾角数值过大或精度过长，请填写实际测量值。") from None


def build_get_command(request_id: int) -> str:
    return f"sleepcfg get {_require_int(request_id, 1, _MAX_ID, '请求编号')}"


def build_mount_command(height_cm: int, pitch_deg: int, request_id: int) -> str:
    height = _require_int(height_cm, 0, 300, "离床垫高度（厘米）")
    pitch = _require_int(pitch_deg, 0, 80, "向下倾角（度）")
    request = _require_int(request_id, 1, _MAX_ID, "请求编号")
    return f"sleepcfg mount {height} {pitch} {request}"


def build_off_command(request_id: int) -> str:
    return f"sleepcfg off {_require_int(request_id, 1, _MAX_ID, '请求编号')}"
