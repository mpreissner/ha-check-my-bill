import json
from datetime import date, timedelta

import pytest
from core.compute import Coverage, CycleTotals
from core.cycles import Cycle
from core.reconcile import Status
from core.record import (
    BilledAmounts,
    CycleRecord,
    Source,
    build_record,
    closed_by_rollover,
    continue_from,
    is_date_correction,
    reprice,
    upgrade_record_dict,
)
from core.tariff import RateSpec, Tariff, TariffVersion

CYCLE = Cycle(date(2026, 10, 3), date(2026, 11, 2))  # 30 days
TARIFF = Tariff(
    (TariffVersion(date(2020, 1, 1), RateSpec(0.10), RateSpec(0.05), fixed_monthly=9.0),)
)


BILL = BilledAmounts(quantity=300.0, cost=55.5)


def totals(imports_cov: float = 1.0) -> CycleTotals:
    return CycleTotals(
        metered=305.0,
        export=2.0,
        netted=303.5,
        utility_export=None,
        coverage=Coverage(imports=imports_cov, exports=1.0),
    )


def test_closed_cycle_record() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.UTILITY, final=True, closed=True, tariff=TARIFF, bill=BILL
    )
    assert record.status is Status.OK
    assert record.cost_basis == "utility"
    assert record.cost is not None
    assert record.cost.total == pytest.approx(300 * 0.15 + 9.0)
    assert not record.estimated
    assert record.cycle == CYCLE


def test_open_cycle_prices_to_date_from_meter() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.MANUAL,
        final=False,
        closed=False,
        tariff=TARIFF,
        cost_until=date(2026, 10, 18),  # 15 of 30 days
    )
    assert record.status is Status.IN_PROGRESS
    assert record.cost_basis == "meter"
    assert record.cost is not None
    assert record.cost.fixed == pytest.approx(4.5)
    assert record.cost.supply == pytest.approx(30.5)
    assert record.estimated


def test_cost_until_on_first_day_has_no_cost() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.UTILITY,
        final=False,
        closed=False,
        tariff=TARIFF,
        cost_until=CYCLE.start,
    )
    assert record.cost is None
    assert record.cost_basis is None


def test_without_tariff_there_is_no_cost() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.BACKFILL, final=True, closed=True, tariff=None, bill=BILL
    )
    assert record.cost is None
    assert record.status is Status.OK


def test_round_trip_through_json() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.UTILITY, final=True, closed=True, tariff=TARIFF
    )
    data = json.loads(json.dumps(record.to_dict()))
    assert CycleRecord.from_dict(data) == record
    assert data["expected_cost"]["total"] == pytest.approx(record.cost.total)  # type: ignore[union-attr]


def test_round_trip_no_data() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.BACKFILL,
        final=True,
        closed=True,
        tariff=None,
    )
    assert record.status is Status.NO_DATA
    assert CycleRecord.from_dict(json.loads(json.dumps(record.to_dict()))) == record


def test_infinite_deviation_is_stored_as_null() -> None:
    zero = CycleTotals(0.0, 0.0, 0.0, None, Coverage(1.0, 1.0))
    record = build_record(
        CYCLE, zero, source=Source.UTILITY, final=True, closed=True, tariff=None, bill=BILL
    )
    assert record.status is Status.MISMATCH
    assert record.to_dict()["deviation_pct"] is None


def test_rollover_closes_at_new_start() -> None:
    previous = Cycle(date(2026, 10, 3), date(2026, 11, 3))  # utility said Nov 2 inclusive
    current = Cycle(date(2026, 11, 2), date(2026, 12, 2))
    assert closed_by_rollover(previous, current) == Cycle(date(2026, 10, 3), date(2026, 11, 2))


def test_rollover_after_missed_cycles_keeps_previous_end() -> None:
    previous = Cycle(date(2026, 8, 3), date(2026, 9, 2))
    current = Cycle(date(2026, 11, 2), date(2026, 12, 2))
    assert closed_by_rollover(previous, current) == previous


def test_no_rollover() -> None:
    current = Cycle(date(2026, 11, 2), date(2026, 12, 2))
    assert closed_by_rollover(None, current) is None
    assert closed_by_rollover(current, current) is None


@pytest.mark.parametrize(
    ("days", "source", "bill", "expected"),
    [
        (1, Source.UTILITY, None, True),
        (30, Source.UTILITY, None, False),
        (1, Source.USER, None, False),
        (1, Source.UTILITY, BilledAmounts(1.0, 1.0), False),
    ],
)
def test_is_date_correction(
    days: int, source: Source, bill: BilledAmounts | None, expected: bool
) -> None:
    start = date(2026, 12, 17)
    record = build_record(
        Cycle(start, start + timedelta(days=days)),
        totals(),
        source=source,
        final=True,
        closed=True,
        tariff=None,
        bill=bill,
    )
    assert is_date_correction(record) is expected


@pytest.mark.parametrize(
    ("sensor_start", "start"),
    [
        (date(2026, 11, 3), date(2026, 11, 2)),
        (date(2026, 11, 2), date(2026, 11, 2)),
        (date(2026, 11, 9), date(2026, 11, 9)),
        (date(2026, 11, 1), date(2026, 11, 1)),
    ],
)
def test_continue_from_newest_cycle(sensor_start: date, start: date) -> None:
    newest = build_record(
        Cycle(date(2026, 10, 3), date(2026, 11, 2)),
        totals(),
        source=Source.UTILITY,
        final=True,
        closed=True,
        tariff=None,
    )
    end = date(2026, 12, 2)
    assert continue_from(Cycle(sensor_start, end), newest) == Cycle(start, end)
    assert continue_from(Cycle(sensor_start, end), None) == Cycle(sensor_start, end)


def test_user_dates_are_not_estimated() -> None:
    record = build_record(CYCLE, totals(), source=Source.USER, final=True, closed=True, tariff=None)
    assert not record.estimated


def test_totals_round_trip() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.BACKFILL, final=True, closed=True, tariff=TARIFF
    )
    assert record.totals == totals()


def test_reprice_follows_tariff_and_tolerance() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.BACKFILL, final=True, closed=True, tariff=TARIFF, bill=BILL
    )
    assert record.cost is not None
    dearer = Tariff(
        (TariffVersion(date(2020, 1, 1), RateSpec(0.20), RateSpec(0.05), fixed_monthly=9.0),)
    )
    repriced = reprice(record, tariff=dearer)
    assert repriced.cost is not None
    assert repriced.cost.supply == pytest.approx(record.cost.supply * 2)
    assert (repriced.source, repriced.final) == (Source.BACKFILL, True)
    assert reprice(record, tariff=TARIFF) == record

    # 300 billed against a 303.5-305 band: outside 0.1%, inside 3%.
    assert record.status is Status.OK
    assert reprice(record, tariff=TARIFF, tolerance=0.001).status is not Status.OK
    assert reprice(record, tariff=None).cost is None


def test_reprice_of_a_dependent_meter_never_warns() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.UTILITY,
        final=True,
        closed=True,
        tariff=None,
        bill=BilledAmounts(quantity=400.0, cost=55.5),
    )
    assert record.status is Status.MISMATCH
    billed = reprice(record, tariff=None, independent=False)
    assert (billed.status, billed.band, billed.calibration_ratio) == (Status.BILLED, None, None)


def test_bill_round_trips_and_survives_reprice() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.UTILITY,
        final=True,
        closed=True,
        tariff=TARIFF,
        bill=BilledAmounts(quantity=301.0, cost=55.5),
    )
    data = json.loads(json.dumps(record.to_dict()))
    assert data["bill"] == {"quantity": 301.0, "cost": 55.5}
    assert CycleRecord.from_dict(data) == record
    assert reprice(record, tariff=None).bill == record.bill
    assert record.utility_quantity == 301.0

    without = build_record(
        CYCLE, totals(), source=Source.USER, final=True, closed=True, tariff=None
    )
    assert without.to_dict()["bill"] is None
    assert without.utility_quantity is None
    legacy = without.to_dict()
    del legacy["bill"]
    assert CycleRecord.from_dict(legacy) == without


def test_stored_interval_reads_are_ignored() -> None:
    record = build_record(
        CYCLE, totals(), source=Source.UTILITY, final=True, closed=True, tariff=None, bill=BILL
    )
    old = record.to_dict()
    old["utility"] = 999.0
    old["coverage"] = {**old["coverage"], "utility": 1.0, "utility_export": None}
    assert CycleRecord.from_dict(old) == record


LEGACY_KEYS = {
    "metered_kwh": "metered",
    "export_kwh": "export",
    "netted_kwh": "netted",
    "utility_export_kwh": "utility_export",
}


def _legacy(data: dict) -> dict:
    """``data`` as 0.1.0b3 stored it, with the kWh-named keys."""
    old = {next((o for o, n in LEGACY_KEYS.items() if n == k), k): v for k, v in data.items()}
    old["bill"] = {"kwh": data["bill"]["quantity"], "cost": data["bill"]["cost"]}
    expected = dict(data["expected_cost"])
    expected["billed_kwh"] = expected.pop("billed_quantity")
    old["expected_cost"] = expected
    return old


def test_legacy_keys_load_and_save_as_new() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.UTILITY,
        final=True,
        closed=True,
        tariff=TARIFF,
        bill=BilledAmounts(quantity=301.0, cost=55.5),
    )
    current = json.loads(json.dumps(record.to_dict()))
    legacy = _legacy(current)
    assert "metered_kwh" in legacy
    assert "kwh" in legacy["bill"]
    assert "billed_kwh" in legacy["expected_cost"]

    loaded = CycleRecord.from_dict(legacy)
    assert loaded == record
    saved = loaded.to_dict()
    assert saved == current
    assert not any(k.endswith("_kwh") for k in saved)


def test_upgrade_record_dict() -> None:
    record = build_record(
        CYCLE,
        totals(),
        source=Source.UTILITY,
        final=True,
        closed=True,
        tariff=TARIFF,
        bill=BilledAmounts(quantity=301.0, cost=55.5),
    )
    current = record.to_dict()
    legacy = _legacy(current)
    assert upgrade_record_dict(current) == current
    assert upgrade_record_dict(legacy) == current
    assert "metered_kwh" in legacy  # the input is not changed
