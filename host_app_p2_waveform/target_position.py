"""Pure position helpers; no tracking, person classification, or synthetic XY.

NOPOINTTX SLEEP/HRRAW diagnostics contain range information only. A position
requires an explicit optional TARGET report or actual Cartesian point data.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
import math
from numbers import Real
import re
from typing import Iterable

if __package__:
    from .parsers import Point, SleepStatus
else:
    from parsers import Point, SleepStatus


# Current project source documents 8 cm/bin. This is a reference assumption,
# not a device readback; any UI presenting it must label it as a reference.
DEFAULT_BIN_SIZE_CM = 8.0
MAX_POINT_SAMPLES = 300
CLUSTER_DISTANCE_CM = 45.0
# Match the existing HIF signed 16-bit Cartesian coordinate representation.
MIN_COORDINATE_CM = -32768
MAX_COORDINATE_CM = 32767
_INTEGER_RE = re.compile(r"[+-]?[0-9]+")


@dataclass(frozen=True)
class TargetPosition:
    timestamp: float
    x_cm: float
    y_cm: float
    z_cm: float
    source: str
    count: int = 1


@dataclass(frozen=True)
class ReferenceZone:
    """Inclusive host reference bounds in cm, not device configuration."""

    x_min: float = -50.0
    x_max: float = 50.0
    y_min: float = 50.0
    y_max: float = 180.0
    z_min: float = -70.0
    z_max: float = 70.0

    def contains(self, pos: TargetPosition) -> bool:
        return (
            self.x_min <= pos.x_cm <= self.x_max
            and self.y_min <= pos.y_cm <= self.y_max
            and self.z_min <= pos.z_cm <= self.z_max
        )


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, Real):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _bounded_integer(text: str, minimum: int, maximum: int) -> int | None:
    if _INTEGER_RE.fullmatch(text) is None:
        return None
    # Bound conversion as well as value; do not convert arbitrarily long ints.
    digits = text.lstrip("+-").lstrip("0") or "0"
    if len(digits) > len(str(max(abs(minimum), abs(maximum)))):
        return None
    value = int(("-" if text.startswith("-") else "") + digits)
    return value if minimum <= value <= maximum else None


def parse_target_line(line: str, timestamp: float) -> TargetPosition | None:
    """Read TARGET V=1 X=<cm> Y=<cm> Z=<cm> [N=<count>] [SRC=<token>].

    V is validity: V=0 returns None, including when XYZ is absent. An explicit
    V=1 makes (0, 0, 0) a genuine position. Coordinates must be entire decimal
    integer tokens in the HIF coordinate bounds. N defaults to 1 and SRC to
    'TARGET'. Malformed, duplicate, or unknown fields fail closed.

    This function is stateless: callers handle clears/expiry and retain valid
    positions outside ReferenceZone as outside, rather than clamping them.
    """
    if not isinstance(line, str) or not _finite_number(timestamp):
        return None
    tokens = line.split()
    if not tokens or tokens[0] != "TARGET":
        return None
    fields: dict[str, str] = {}
    for token in tokens[1:]:
        key, separator, value = token.partition("=")
        if (
            not separator
            or not value
            or "=" in value
            or key not in {"V", "X", "Y", "Z", "N", "SRC"}
            or key in fields
        ):
            return None
        fields[key] = value
    if fields.get("V") != "1" or not {"X", "Y", "Z"}.issubset(fields):
        return None
    coordinates = tuple(
        _bounded_integer(fields[axis], MIN_COORDINATE_CM, MAX_COORDINATE_CM)
        for axis in ("X", "Y", "Z")
    )
    if any(value is None for value in coordinates):
        return None
    count = _bounded_integer(fields.get("N", "1"), 1, 65535)
    if count is None:
        return None
    x, y, z = coordinates
    return TargetPosition(
        timestamp=float(timestamp),
        x_cm=float(x),
        y_cm=float(y),
        z_cm=float(z),
        source=fields.get("SRC", "TARGET"),
        count=count,
    )


def position_from_points(
    points: Iterable[Point], timestamp: float
) -> TargetPosition | None:
    """Return one reflection-cluster candidate from this frame only.

    Inspect at most the first 300 input samples (including rejected samples).
    Both motion and micro points participate, but polar/incomplete/nonfinite
    coordinates do not. Connected components use a 45 cm 3D neighbor radius.
    Select by point count, then mean finite SNR, then nearest centroid to the
    radar; coordinate order breaks exact ties independently of input order.
    The centroid describes reflections, not an identified human. No history,
    zone preference, interpolation, or virtual-human smoothing is applied.
    """
    if not _finite_number(timestamp):
        return None
    samples: list[tuple[float, float, float, float]] = []
    for point in islice(points, MAX_POINT_SAMPLES):
        if point.kind not in {"motion", "micro"}:
            continue
        coordinates = (point.x_cm, point.y_cm, point.z_cm)
        if not all(
            _finite_number(value)
            and MIN_COORDINATE_CM <= value <= MAX_COORDINATE_CM
            for value in coordinates
        ):
            continue
        snr = float(point.snr_db) if _finite_number(point.snr_db) else 0.0
        samples.append((*map(float, coordinates), snr))
    if not samples:
        return None
    samples.sort()
    remaining = set(range(len(samples)))
    candidates: list[tuple[int, float, float, float, float, float]] = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        component = [start]
        pending = [start]
        while pending:
            current = samples[pending.pop()]
            neighbors = [
                index
                for index in sorted(remaining)
                if sum((current[axis] - samples[index][axis]) ** 2 for axis in range(3))
                <= CLUSTER_DISTANCE_CM ** 2
            ]
            remaining.difference_update(neighbors)
            component.extend(neighbors)
            pending.extend(neighbors)
        count = len(component)
        x, y, z, mean_snr = (
            sum(samples[index][axis] / count for index in sorted(component))
            for axis in range(4)
        )
        candidates.append((count, mean_snr, -(x * x + y * y + z * z), -x, -y, -z))
    count, _, _, neg_x, neg_y, neg_z = max(candidates)
    return TargetPosition(
        float(timestamp), -neg_x, -neg_y, -neg_z, "点云聚类候选", count
    )


def range_hint_from_status(
    status: SleepStatus, bin_size_cm: float = DEFAULT_BIN_SIZE_CM
) -> float | None:
    """Return an approximate radial distance in meters, never XY or position.

    bin_size_cm is a positive finite number in centimeters/bin, not meters or
    a unit-suffixed string. The default is a source reference, not readback.
    Positive Bbin and Bamp are required; missing/invalid diagnostics yield None.
    """
    target_bin = getattr(status, "breath_target_bin", None)
    amplitude = getattr(status, "breath_phase_amp", None)
    if not all(_finite_number(value) and value > 0 for value in (
        bin_size_cm, target_bin, amplitude
    )):
        return None
    if target_bin != int(target_bin):
        return None
    # Divide first to avoid an unnecessary overflowing intermediate product.
    distance_m = float(target_bin) * (float(bin_size_cm) / 100.0)
    return distance_m if math.isfinite(distance_m) and distance_m > 0 else None
