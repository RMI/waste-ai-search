"""Converting batch 1's resolved.csv and reviewed Review_Queue into accepted_values.csv."""
from __future__ import annotations

import csv
from datetime import datetime

import pytest
from openpyxl import Workbook

from waste_ai_search.batch1_accepted import (
    ConversionError,
    convert,
    convert_batch1,
    read_workbook,
)
from waste_ai_search.schema import ACCEPTED_VALUES_HEADERS, RESOLVED_HEADERS, REVIEW_QUEUE_HEADERS


def resolved_row(**cells) -> dict[str, str]:
    row = {header: "" for header in RESOLVED_HEADERS}
    row.update(
        site_id="101", site_name="Eastview Landfill", country_iso3="CAN", attribute_name="operator",
        resolved_value="City of Guelph", resolution="Filled empty baseline", validation_status="Auto-validated",
        winning_source_url="https://example.org/permit", winning_source_tier="Tier 1", value_date="2021",
    )
    row.update(cells)
    return row


def queue_row(**cells) -> dict[str, str]:
    row = {header: "" for header in REVIEW_QUEUE_HEADERS}
    row.update(
        site_id="102", site_name="Foxhall", country_iso3="GBR", attribute_name="opening_year",
        resolved_value="1974", resolved_unit="year", winning_source_url="https://example.org/news",
        winning_source_tier="Tier 3", value_date="2019-05", validation_status="Validated",
        reviewer="Yuchen", reviewed_date="2026-10-20",
    )
    row.update(cells)
    return row


def only(resolved=(), queue=()) -> dict[str, str]:
    values = convert(list(resolved), list(queue)).values
    assert len(values) == 1
    return values[0]


def loads_nothing(resolved=(), queue=()) -> bool:
    return convert(list(resolved), list(queue)).values == []


# --- resolved.csv ----------------------------------------------------------------------------------
def test_an_auto_validated_value_loads_as_approved_by_the_rules():
    value = only(resolved=[resolved_row()])
    assert value == {
        "run_id": "batch1", "site_id": "101", "site_name": "Eastview Landfill", "country_iso3": "CAN",
        "attribute_name": "operator", "value": "City of Guelph", "unit": "", "year": "2021",
        "is_year_exact": "TRUE", "source_url": "https://example.org/permit", "source_tier": "Tier 1",
        "approved_by": "auto", "reviewed_date": "", "review_id": "resolved.csv line 2",
    }


@pytest.mark.parametrize("cells", [
    {"validation_status": "Nothing to review"},
    {"resolution": "Conflicts with baseline"},
    {"resolved_value": ""},
    {"attribute_name": "found_facility_name"},
])
def test_other_resolved_rows_load_nothing(cells):
    assert loads_nothing(resolved=[resolved_row(**cells)])


# --- Review_Queue ----------------------------------------------------------------------------------
def test_a_validated_value_loads_as_the_search_found_it():
    value = only(queue=[queue_row()])
    assert (value["value"], value["year"], value["is_year_exact"]) == ("1974", "2019", "TRUE")
    assert (value["approved_by"], value["reviewed_date"], value["review_id"]) == ("Yuchen", "2026-10-20", "Review_Queue row 2")


@pytest.mark.parametrize("status", ["Validated", "Rejected", "rejected"])
def test_an_sme_correction_loads_whether_the_row_was_validated_or_rejected(status):
    value = only(queue=[queue_row(validation_status=status, corrected_value="1981")])
    assert (value["value"], value["year"], value["is_year_exact"]) == ("1981", "2019", "TRUE")


@pytest.mark.parametrize("cells", [
    {"validation_status": "Rejected"},
    {"validation_status": "Needs review"},
    {"validation_status": ""},
    {"validation_status": "Needs review", "corrected_value": "1981"},
    {"attribute_name": "found_latitude"},
])
def test_rejected_and_undecided_rows_load_nothing(cells):
    assert loads_nothing(queue=[queue_row(**cells)])


def test_an_unknown_decision_stops_naming_the_row():
    with pytest.raises(ConversionError, match=r"Review_Queue row 3: validation_status 'Approved'"):
        convert([], [queue_row(), queue_row(site_id="103", validation_status="Approved")])


def test_a_coordinates_note_is_left_out_and_the_rows_own_decision_stands():
    note = "Coordinates update: 54.7807, -101.914955"
    assert only(queue=[queue_row(corrected_value=note)])["value"] == "1974"
    assert loads_nothing(queue=[queue_row(validation_status="Rejected", corrected_value=note)])


def test_a_correction_of_an_outdated_value_loads_at_the_run_year_not_exact():
    value = only(queue=[queue_row(validation_status="Rejected", rejection_reason="Outdated", corrected_value="Inactive",
                                  attribute_name="facility_status")])
    assert (value["value"], value["year"], value["is_year_exact"]) == ("Inactive", "2026", "FALSE")


@pytest.mark.parametrize("value_date", ["", "last week", "1949", "2031-01"])
def test_a_value_without_a_usable_date_loads_at_the_run_year_not_exact(value_date):
    value = only(queue=[queue_row(value_date=value_date)])
    assert (value["year"], value["is_year_exact"]) == ("2026", "FALSE")


def test_a_validation_with_no_reviewer_named_is_approved_by_an_sme():
    assert only(queue=[queue_row(reviewer="")])["approved_by"] == "SME"


# --- values ----------------------------------------------------------------------------------------
def test_a_correction_is_read_as_accept_reviews_reads_one():
    assert only(queue=[queue_row(attribute_name="facility_status", corrected_value="Closed")])["value"] == "Inactive"
    assert only(queue=[queue_row(attribute_name="has_flare", corrected_value="Yes")])["value"] == "TRUE"
    assert only(queue=[queue_row(attribute_name="annual_incoming_waste_metric_tonnes", corrected_value="120,000")])["value"] == "120000"


def test_a_correction_that_cant_be_read_stops_naming_the_row():
    with pytest.raises(ConversionError, match=r"Review_Queue row 2: corrected_value 'about half' can't be read"):
        convert([], [queue_row(attribute_name="annual_incoming_waste_metric_tonnes", corrected_value="about half")])


def test_one_choice_answers_are_spelled_as_the_database_lists_them():
    value = only(queue=[queue_row(attribute_name="facility_type", corrected_value="Transfer station")])
    assert value["value"] == "Transfer Station"


def test_a_one_choice_answer_the_database_doesnt_list_stops():
    with pytest.raises(ConversionError, match=r"resolved.csv line 2: facility_type 'Quarry'"):
        convert([resolved_row(attribute_name="facility_type", resolved_value="Quarry")], [])


def test_a_value_with_no_site_id_stops():
    with pytest.raises(ConversionError, match=r"no site_id: resolved.csv line 2"):
        convert([resolved_row(site_id="")], [])


def test_two_values_for_one_site_attribute_and_year_stop_naming_both():
    with pytest.raises(ConversionError, match=r"site 101, facility_status for 2021: 'Active' \(resolved.csv line 2\); "
                                              r"'Inactive' \(Review_Queue row 2\)"):
        convert(
            [resolved_row(attribute_name="facility_status", resolved_value="Active")],
            [queue_row(site_id="101", attribute_name="facility_status", corrected_value="Inactive", value_date="2021")],
        )


def test_an_attribute_that_isnt_yearly_takes_one_value_per_site_whatever_its_years():
    with pytest.raises(ConversionError, match=r"site 101, opening_year: "):
        convert([resolved_row(attribute_name="opening_year", resolved_value="1974", value_date="2019")],
                [queue_row(site_id="101", value_date="2020")])


def test_values_for_different_years_of_a_yearly_attribute_both_load():
    values = convert(
        [resolved_row(attribute_name="facility_status", resolved_value="Active", value_date="2015")],
        [queue_row(site_id="101", attribute_name="facility_status", resolved_value="Inactive", value_date="2021")],
    ).values
    assert [(value["year"], value["value"]) for value in values] == [("2015", "Active"), ("2021", "Inactive")]


# --- files -----------------------------------------------------------------------------------------
def write_workbook(path, rows, settings=(("run_id", "batch1"), ("site_id_key", "wastemap_id")), header=None):
    workbook = Workbook()
    queue = workbook.active
    queue.title = "Review_Queue"
    header = header or list(REVIEW_QUEUE_HEADERS)
    queue.append(header)
    for row in rows:
        queue.append([row.get(column.strip(), "") for column in header])
    config = workbook.create_sheet("Run_Config")
    config.append(["setting", "value"])
    for setting in settings:
        config.append(list(setting))
    workbook.save(path)


def write_resolved(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESOLVED_HEADERS)
        writer.writeheader()
        writer.writerows(rows)


def test_batch1_is_written_as_accept_reviews_writes_accepted_values(tmp_path):
    write_resolved(tmp_path / "resolved.csv", [resolved_row()])
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row(validation_status="Rejected"), queue_row()])
    conversion = convert_batch1(tmp_path / "resolved.csv", tmp_path / "batch1_review.xlsx", tmp_path / "out")

    with (tmp_path / "out" / "accepted_values.csv").open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        written = list(reader)
    assert reader.fieldnames == ACCEPTED_VALUES_HEADERS
    assert [row["review_id"] for row in written] == ["resolved.csv line 2", "Review_Queue row 3"]
    assert conversion.counts == {"resolved.csv": 1, "Review_Queue": 1}


def test_a_workbook_not_rekeyed_to_wastemap_id_stops(tmp_path):
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row()], settings=(("run_id", "batch1"),))
    with pytest.raises(ConversionError, match="Re-key it"):
        read_workbook(tmp_path / "batch1_review.xlsx")


def test_another_runs_workbook_stops(tmp_path):
    write_workbook(tmp_path / "batch2_review.xlsx", [queue_row()], settings=(("run_id", "batch2"), ("site_id_key", "wastemap_id")))
    with pytest.raises(ConversionError, match="run_id 'batch2'"):
        read_workbook(tmp_path / "batch2_review.xlsx")


def test_cells_are_read_as_text_and_headers_without_the_spaces_typed_around_them(tmp_path):
    header = [f"{column}\t" if column == "validation_status" else column for column in REVIEW_QUEUE_HEADERS]
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row(site_id=102.0, value_date=datetime(2019, 5, 1))], header=header)
    (row,) = read_workbook(tmp_path / "batch1_review.xlsx")
    assert (row["site_id"], row["validation_status"], row["value_date"]) == ("102", "Validated", "2019-05-01")


def test_something_written_under_no_header_stops(tmp_path):
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row()], header=[*REVIEW_QUEUE_HEADERS, "", ""])
    from openpyxl import load_workbook

    workbook = load_workbook(tmp_path / "batch1_review.xlsx")
    workbook["Review_Queue"].cell(row=2, column=len(REVIEW_QUEUE_HEADERS) + 2, value="moved here")
    workbook.save(tmp_path / "batch1_review.xlsx")
    with pytest.raises(ConversionError, match="Review_Queue row 2 has values under columns with no header"):
        read_workbook(tmp_path / "batch1_review.xlsx")


def test_a_review_queue_with_other_columns_stops(tmp_path):
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row()], header=[*REVIEW_QUEUE_HEADERS, "corrected_value_date"])
    with pytest.raises(ConversionError, match=r"unexpected \['corrected_value_date'\]"):
        read_workbook(tmp_path / "batch1_review.xlsx")


def test_a_repeated_column_stops(tmp_path):
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row()], header=[*REVIEW_QUEUE_HEADERS, "site_id"])
    with pytest.raises(ConversionError, match=r"repeated \['site_id'\]"):
        read_workbook(tmp_path / "batch1_review.xlsx")


@pytest.mark.parametrize("tab, message", [("Run_Config", "Re-key it"), ("Review_Queue", "no Review_Queue tab")])
def test_a_workbook_missing_a_tab_stops(tmp_path, tab, message):
    write_workbook(tmp_path / "batch1_review.xlsx", [queue_row()])
    from openpyxl import load_workbook

    workbook = load_workbook(tmp_path / "batch1_review.xlsx")
    workbook.create_sheet("Leads")
    del workbook[tab]
    workbook.save(tmp_path / "batch1_review.xlsx")
    with pytest.raises(ConversionError, match=message):
        read_workbook(tmp_path / "batch1_review.xlsx")


def test_resolved_csv_with_other_columns_stops(tmp_path):
    (tmp_path / "resolved.csv").write_text("site_id,value\n101,x\n", encoding="utf-8")
    write_workbook(tmp_path / "batch1_review.xlsx", [])
    with pytest.raises(ConversionError, match="not batch 1's resolved.csv columns"):
        convert_batch1(tmp_path / "resolved.csv", tmp_path / "batch1_review.xlsx", tmp_path)
