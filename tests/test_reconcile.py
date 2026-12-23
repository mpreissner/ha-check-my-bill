from functools import partial

import pytest
from core.compute import Coverage, CycleTotals
from core.reconcile import Band, Status, band, calibration_ratio
from core.reconcile import reconcile as reconcile_default
from core.tariff import ExportMode

FULL = Coverage(imports=1.0, exports=1.0)
# The band arithmetic below is worked at 2%.
reconcile = partial(reconcile_default, tolerance=0.02)


def make(
    *,
    metered: float = 82.6,
    netted: float | None = 60.4,
    export: float | None = 30.0,
    coverage: Coverage = FULL,
) -> CycleTotals:
    return CycleTotals(metered, export, netted, None, coverage)


def test_sub_hourly_netting_meter_is_ok() -> None:
    # The observed pattern: the meter lands between hourly-netted and gross import.
    result = reconcile(make(), ExportMode.NONE, final=True, billed=74.3)
    assert result.status is Status.OK
    assert result.deviation_pct == 0.0
    assert result.band == Band(pytest.approx(60.4 * 0.98), pytest.approx(82.6 * 1.02))


@pytest.mark.parametrize(
    ("billed", "status"),
    [
        (82.6 * 1.03, Status.WARN),
        (82.6 * 1.05, Status.MISMATCH),
        (60.4 * 0.97, Status.WARN),
        (60.4 * 0.90, Status.MISMATCH),
    ],
)
def test_outside_band(billed: float, status: Status) -> None:
    result = reconcile(make(), ExportMode.NONE, final=True, billed=billed)
    assert result.status is status
    assert result.deviation_pct != 0.0


def test_deviation_is_signed() -> None:
    assert reconcile(make(), ExportMode.NONE, final=True, billed=90.0).deviation_pct > 0
    assert reconcile(make(), ExportMode.NONE, final=True, billed=50.0).deviation_pct < 0


def test_no_export_band_is_tight() -> None:
    totals = make(metered=100.0, netted=100.0, export=0.0)
    assert reconcile(totals, ExportMode.NONE, final=True, billed=103.0).status is Status.WARN


def test_daily_only_data_uses_gross_for_low_edge() -> None:
    assert band(make(netted=None), ExportMode.NONE, 0.0) == Band(82.6, 82.6)


def test_net_metering_band_is_centered_on_net() -> None:
    result = reconcile(make(), ExportMode.NET_METERING, final=True, billed=52.6)
    assert result.status is Status.OK
    assert result.band == Band(pytest.approx(52.6 * 0.98), pytest.approx(52.6 * 1.02))


def test_net_near_zero_keeps_a_usable_band() -> None:
    totals = make(metered=300.0, netted=None, export=300.0)
    result = reconcile(totals, ExportMode.NET_METERING, final=True, billed=0.5)
    assert result.band == Band(pytest.approx(-1.0), pytest.approx(1.0))
    assert result.status is Status.OK


@pytest.mark.parametrize("billed", [None, 0.0])
@pytest.mark.parametrize("independent", [True, False])
def test_without_a_bill_nothing_is_compared(billed: float | None, independent: bool) -> None:
    for final, status in ((True, Status.NO_DATA), (False, Status.IN_PROGRESS)):
        result = reconcile(
            make(), ExportMode.NONE, final=final, billed=billed, independent=independent
        )
        assert result.status is status
        assert result.band is None
        assert result.deviation_pct is None


@pytest.mark.parametrize("billed", [1.0, 74.3, 500.0])
def test_billing_data_alone_never_warns(billed: float) -> None:
    result = reconcile(make(), ExportMode.NONE, final=True, billed=billed, independent=False)
    assert result.status is Status.BILLED
    assert result.utility == billed
    assert result.band is None


def test_incomplete_cycle_is_never_mismatch() -> None:
    totals = make(coverage=Coverage(imports=0.95, exports=1.0))
    closed = reconcile(totals, ExportMode.NONE, final=True, billed=10.0)
    running = reconcile(totals, ExportMode.NONE, final=False, billed=10.0)
    assert (closed.status, running.status) == (Status.NO_DATA, Status.IN_PROGRESS)
    assert closed.deviation_pct is None


@pytest.mark.parametrize("mode", list(ExportMode))
def test_incomplete_export_is_never_mismatch(mode: ExportMode) -> None:
    totals = make(coverage=Coverage(imports=1.0, exports=0.5))
    assert reconcile(totals, mode, final=True, billed=52.6).status is Status.NO_DATA
    assert reconcile(totals, mode, final=False, billed=52.6).status is Status.IN_PROGRESS


@pytest.mark.parametrize("bad", [-0.1, 1.0])
def test_tolerance_validated(bad: float) -> None:
    with pytest.raises(ValueError, match="tolerance"):
        reconcile(make(), ExportMode.NONE, final=True, tolerance=bad)


def test_calibration_ratio() -> None:
    totals = make(metered=100.0, netted=100.0, export=0.0)
    assert calibration_ratio(totals, 101.9) == pytest.approx(1.019)
    assert calibration_ratio(make(metered=100.0, export=None), 101.9) == pytest.approx(1.019)


def test_calibration_ratio_needs_clean_cycle() -> None:
    assert calibration_ratio(make(), 74.3) is None  # has export
    assert calibration_ratio(make(export=0.0), None) is None
    partial_data = Coverage(imports=0.5)
    assert calibration_ratio(make(export=0.0, coverage=partial_data), 50.0) is None
    assert calibration_ratio(make(metered=0.0, export=0.0), 1.0) is None


def test_default_tolerance_is_three_percent() -> None:
    def status(billed: float) -> Status:
        return reconcile_default(make(), ExportMode.NONE, final=True, billed=billed).status

    assert status(85.0) is Status.OK  # 82.6 + 3% = 85.08
    assert status(86.0) is Status.WARN
