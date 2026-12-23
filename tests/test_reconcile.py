from functools import partial

import pytest
from core.compute import Coverage, CycleTotals
from core.reconcile import Band, Status, band, calibration_ratio
from core.reconcile import reconcile as reconcile_default
from core.tariff import ExportMode

FULL = Coverage(imports=1.0, exports=1.0, utility=1.0)
# The band arithmetic below is worked at 2%.
reconcile = partial(reconcile_default, tolerance=0.02)


def make(
    utility: float | None,
    *,
    metered: float = 82.6,
    netted: float | None = 60.4,
    export: float | None = 30.0,
    coverage: Coverage = FULL,
) -> CycleTotals:
    return CycleTotals(
        metered=metered,
        export=export,
        netted=netted,
        utility=utility,
        utility_export=None,
        coverage=coverage,
    )


def test_sub_hourly_netting_meter_is_ok() -> None:
    # The observed pattern: the meter lands between hourly-netted and gross import.
    result = reconcile(make(74.3), ExportMode.NONE, final=True)
    assert result.status is Status.OK
    assert result.deviation_pct == 0.0
    assert result.band == Band(pytest.approx(60.4 * 0.98), pytest.approx(82.6 * 1.02))


@pytest.mark.parametrize(
    ("utility", "status"),
    [
        (82.6 * 1.03, Status.WARN),
        (82.6 * 1.05, Status.MISMATCH),
        (60.4 * 0.97, Status.WARN),
        (60.4 * 0.90, Status.MISMATCH),
    ],
)
def test_outside_band(utility: float, status: Status) -> None:
    result = reconcile(make(utility), ExportMode.NONE, final=True)
    assert result.status is status
    assert result.deviation_pct != 0.0


def test_deviation_is_signed() -> None:
    assert reconcile(make(90.0), ExportMode.NONE, final=True).deviation_pct > 0
    assert reconcile(make(50.0), ExportMode.NONE, final=True).deviation_pct < 0


def test_no_export_band_is_tight() -> None:
    totals = make(103.0, metered=100.0, netted=100.0, export=0.0)
    assert reconcile(totals, ExportMode.NONE, final=True).status is Status.WARN


def test_daily_only_data_uses_gross_for_low_edge() -> None:
    assert band(make(None, netted=None), ExportMode.NONE, 0.0) == Band(82.6, 82.6)


def test_net_metering_band_is_centered_on_net() -> None:
    totals = make(52.6, metered=82.6, export=30.0)
    result = reconcile(totals, ExportMode.NET_METERING, final=True)
    assert result.status is Status.OK
    assert result.band == Band(pytest.approx(52.6 * 0.98), pytest.approx(52.6 * 1.02))


def net(
    utility: float,
    utility_export: float,
    *,
    metered: float,
    export: float,
    utility_exports: float = 1.0,
) -> CycleTotals:
    coverage = Coverage(imports=1.0, exports=1.0, utility=1.0, utility_exports=utility_exports)
    return CycleTotals(metered, export, None, utility, utility_export, coverage)


def test_net_metering_compares_net_with_net() -> None:
    result = reconcile(
        net(900.0, 150.0, metered=905.0, export=170.0), ExportMode.NET_METERING, final=True
    )
    assert result.utility == pytest.approx(750.0)
    assert result.band == Band(pytest.approx(735 * 0.98), pytest.approx(735 * 1.02))
    assert result.status is Status.WARN


def test_net_export_month() -> None:
    totals = net(200.0, 500.0, metered=205.0, export=505.0)
    result = reconcile(totals, ExportMode.NET_METERING, final=True)
    assert result.band == Band(pytest.approx(-306.0), pytest.approx(-294.0))
    assert result.status is Status.OK
    high = reconcile(
        net(200.0, 470.0, metered=205.0, export=505.0), ExportMode.NET_METERING, final=True
    )
    assert high.status is Status.MISMATCH
    assert high.deviation_pct > 0


def test_net_near_zero_keeps_a_usable_band() -> None:
    totals = net(300.5, 300.0, metered=300.0, export=300.0)
    result = reconcile(totals, ExportMode.NET_METERING, final=True)
    assert result.band == Band(pytest.approx(-1.0), pytest.approx(1.0))
    assert result.status is Status.OK


def test_net_metering_needs_complete_utility_export() -> None:
    totals = net(900.0, 100.0, metered=905.0, export=170.0, utility_exports=0.5)
    assert reconcile(totals, ExportMode.NET_METERING, final=True).status is Status.NO_DATA


def test_no_utility_statistic() -> None:
    result = reconcile(make(None), ExportMode.NONE, final=True)
    assert result.status is Status.NO_DATA
    assert result.band is None


def test_lagging_utility_is_in_progress_never_mismatch() -> None:
    coverage = Coverage(imports=1.0, exports=1.0, utility=0.9)
    result = reconcile(make(10.0, coverage=coverage), ExportMode.NONE, final=False)
    assert result.status is Status.IN_PROGRESS
    assert result.deviation_pct is None


def test_incomplete_closed_cycle_is_no_data() -> None:
    coverage = Coverage(imports=0.95, exports=1.0, utility=1.0)
    result = reconcile(make(10.0, coverage=coverage), ExportMode.NONE, final=True)
    assert result.status is Status.NO_DATA


@pytest.mark.parametrize("mode", list(ExportMode))
def test_incomplete_export_is_never_mismatch(mode: ExportMode) -> None:
    coverage = Coverage(imports=1.0, exports=0.5, utility=1.0)
    totals = make(52.6, coverage=coverage)
    assert reconcile(totals, mode, final=True).status is Status.NO_DATA
    assert reconcile(totals, mode, final=False).status is Status.IN_PROGRESS


@pytest.mark.parametrize("bad", [-0.1, 1.0])
def test_tolerance_validated(bad: float) -> None:
    with pytest.raises(ValueError, match="tolerance"):
        reconcile(make(74.3), ExportMode.NONE, final=True, tolerance=bad)


def test_calibration_ratio() -> None:
    totals = make(101.9, metered=100.0, netted=100.0, export=0.0)
    assert calibration_ratio(totals) == pytest.approx(1.019)
    assert calibration_ratio(make(101.9, metered=100.0, export=None)) == pytest.approx(1.019)


def test_calibration_ratio_needs_clean_cycle() -> None:
    assert calibration_ratio(make(74.3)) is None  # has export
    assert calibration_ratio(make(None, export=0.0)) is None
    partial = Coverage(imports=1.0, utility=0.5)
    assert calibration_ratio(make(50.0, export=0.0, coverage=partial)) is None
    assert calibration_ratio(make(1.0, metered=0.0, export=0.0)) is None


def test_default_tolerance_is_five_percent() -> None:
    assert reconcile_default(make(86.0), ExportMode.NONE, final=True).status is Status.OK
    assert reconcile_default(make(90.0), ExportMode.NONE, final=True).status is Status.WARN


@pytest.mark.parametrize("utility", [None, 90.0])
def test_billed_quantity_replaces_the_reads(utility: float | None) -> None:
    partial_reads = Coverage(imports=1.0, exports=1.0, utility=0.4)
    totals = make(utility, coverage=partial_reads)
    result = reconcile(totals, ExportMode.NONE, final=True, billed=74.3)
    assert result.status is Status.OK


def test_billed_quantity_is_already_net() -> None:
    totals = CycleTotals(
        metered=800.0,
        export=300.0,
        netted=600.0,
        utility=800.0,
        utility_export=250.0,
        coverage=Coverage(imports=1.0, exports=1.0, utility=1.0, utility_exports=1.0),
    )
    # The reads net to 550, outside the band around 500; the bill says 500.
    reads = reconcile(totals, ExportMode.NET_METERING, final=True)
    billed = reconcile(totals, ExportMode.NET_METERING, final=True, billed=500.0)
    assert (reads.status, billed.status) == (Status.MISMATCH, Status.OK)


def test_billed_quantity_still_needs_full_meter_data() -> None:
    totals = make(74.3, coverage=Coverage(imports=0.5, exports=1.0, utility=1.0))
    result = reconcile(totals, ExportMode.NONE, final=True, billed=74.3)
    assert result.status is Status.NO_DATA


def test_zero_bill_falls_back_to_the_reads() -> None:
    result = reconcile(make(74.3), ExportMode.NONE, final=True, billed=0.0)
    assert result == reconcile(make(74.3), ExportMode.NONE, final=True)
