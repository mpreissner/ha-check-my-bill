"""Compare the quantity on the utility's bill against what HA measured.

A meter that nets export against import within sub-hourly intervals reads somewhere
between HA's hourly-netted import and its gross import, so with export the check is a
band rather than a point. With net metering the utility bills import minus export, so both
sides are compared net, and either can be negative. See docs/specs/bill-validation.md §3.5.
"""

from dataclasses import dataclass
from enum import StrEnum

from .compute import CycleTotals
from .tariff import ExportMode

DEFAULT_TOLERANCE = 0.03
CALIBRATION_MAX_EXPORT = 0.01
"""A cycle with less export than this counts as export-free for the calibration ratio."""
NET_MIN_BASIS = 50.0
"""The smallest net quantity the tolerance is applied to, so a month that nets out near zero
does not get a near-zero band."""


class Status(StrEnum):
    """Outcome of comparing the billed quantity with HA's measurement."""

    OK = "ok"
    WARN = "warn"
    MISMATCH = "mismatch"
    NO_DATA = "no_data"
    IN_PROGRESS = "in_progress"
    BILLED = "billed"
    """There is a bill, but HA's figure comes from the utility too, so nothing checks it."""


@dataclass(frozen=True, slots=True)
class Band:
    """An inclusive quantity range."""

    low: float
    high: float

    def contains(self, value: float) -> bool:
        """Whether ``value`` lies inside the band."""
        return self.low <= value <= self.high

    def deviation_pct(self, value: float) -> float:
        """Signed % distance from the nearest edge; zero inside the band."""
        if value < self.low:
            return (value - self.low) / abs(self.low) * 100 if self.low else float("-inf")
        if value > self.high:
            return (value - self.high) / abs(self.high) * 100 if self.high else float("inf")
        return 0.0


def band(totals: CycleTotals, mode: ExportMode, tolerance: float) -> Band:
    """The range the billed quantity should fall in."""
    export = totals.export or 0.0
    if mode is ExportMode.NET_METERING:
        center = totals.metered - export
        margin = max(abs(center), NET_MIN_BASIS) * tolerance
        return Band(center - margin, center + margin)
    low = totals.netted if totals.netted is not None else totals.metered
    return Band(low * (1 - tolerance), totals.metered * (1 + tolerance))


def billed_value(billed: float | None) -> float | None:
    """The bill's quantity if it can be compared.

    How a utility prints a net-export month is unknown, so zero and below are not compared.
    """
    return billed if billed is not None and billed > 0 else None


@dataclass(frozen=True, slots=True)
class Reconciliation:
    """Result for one cycle."""

    status: Status
    band: Band | None
    utility: float | None
    deviation_pct: float | None


def reconcile(
    totals: CycleTotals,
    mode: ExportMode,
    *,
    final: bool,
    tolerance: float = DEFAULT_TOLERANCE,
    billed: float | None = None,
    independent: bool = True,
) -> Reconciliation:
    """Classify a cycle.

    The bill is the utility's only side of the comparison. ``final`` says the cycle has
    closed: without a bill or complete data it is then ``no_data``, otherwise
    ``in_progress``. Neither ever produces ``warn`` or ``mismatch``.

    ``independent`` says HA's meter is not the utility's own data. When it is, there is
    nothing to check the bill against.
    """
    billed = billed_value(billed)
    if not 0 <= tolerance < 1:
        raise ValueError(f"tolerance must be in [0, 1), got {tolerance}")
    pending = Status.NO_DATA if final else Status.IN_PROGRESS
    if billed is None:
        return Reconciliation(pending, None, None, None)
    if not independent:
        return Reconciliation(Status.BILLED, None, billed, None)

    expected = band(totals, mode, tolerance)
    # Missing export hours count as zero, which inflates the netted low edge (and the
    # net-metering center), so export completeness matters in every mode.
    complete = totals.coverage.imports == 1.0
    if totals.coverage.exports is not None:
        complete = complete and totals.coverage.exports == 1.0
    if not complete:
        return Reconciliation(pending, expected, billed, None)

    if expected.contains(billed):
        status = Status.OK
    elif band(totals, mode, min(2 * tolerance, 0.99)).contains(billed):
        status = Status.WARN
    else:
        status = Status.MISMATCH
    return Reconciliation(status, expected, billed, expected.deviation_pct(billed))


def calibration_ratio(totals: CycleTotals, billed: float | None) -> float | None:
    """billed quantity / HA quantity for an export-free cycle with complete data, else None.

    A stable ratio away from 1.0 points at CT or meter calibration, not at the bill.
    """
    billed = billed_value(billed)
    if billed is None or totals.metered <= 0 or totals.coverage.imports != 1.0:
        return None
    if (totals.export or 0.0) > CALIBRATION_MAX_EXPORT:
        return None
    return billed / totals.metered
