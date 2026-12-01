"""Convert batch 1's resolved.csv and reviewed Review_Queue into accepted_values.csv.

Batch 1 (Canada, the UK, Australia, New Zealand and Ireland, October 2026) ran before the
approve-sources plan, so it left no accepted_values.csv. This is that plan's build step 5
(docs/plans/2026-10-21-approve-sources-site-by-site.md): it writes one, so ingestion loads batch 1
the way it loads every later run (RMI/waste_data_ingestion_pipeline#261), and only the values that
load reach it. A rejected value stays here, in the workbook.

Batch 1 approved values one at a time, so a value loads when:

| From | Row | Value written | approved_by |
|---|---|---|---|
| resolved.csv | Auto-validated, and its resolution confirms, fills or overrides our value | resolved_value | auto |
| Review_Queue | Validated | corrected_value where the SME typed one, else resolved_value | the reviewer |
| Review_Queue | Rejected, with a corrected_value | corrected_value | the reviewer |

A Review_Queue row rejected without a correction, still 'Needs review', or blank loads nothing.
Any other validation_status stops the conversion, naming the row.

- **Names and coordinates are left out.** Later runs never send a found name or location (a source's
  only show that it is about the facility), so found_facility_name, found_latitude and
  found_longitude don't load, nor does a correction written as a coordinates note ('Coordinates
  update: 54.78, -101.91'); that row's own decision stands. Whether batch 1's SME-validated names
  should rename facilities is a question for its SMEs first (Hugh, 2 November 2026).
- **Years.** A value loads at the year its value_date starts with, from 1950 to 2026, and otherwise
  at 2026, the year batch 1 ran (arbitration.value_year); is_year_exact says which, as accept-reviews
  writes it. A correction of a value rejected as 'Outdated' is newer than its source, so it loads at
  2026, not exact.
- **Corrections** are read as accept-reviews reads an SME's (accept_reviews.corrected_as_held):
  converted, mapped and range-checked like the search's own values, so 'Closed' is 'Inactive' and
  'Yes' is 'TRUE'. One that can't be read stops the conversion, naming the row.
- **One-choice answers** (facility_status, facility_type, waste_depth) are spelled as the database
  lists them, whatever case they were typed in ('Transfer station'). An answer that isn't one stops
  the conversion.
- **review_id.** Batch 1 has no site-source pairs, so each value's review_id names the row it came
  from: 'resolved.csv line 17' or 'Review_Queue row 245', numbered as a text editor and Excel number
  them (the header is 1).
- **Stops**, naming the rows, on a value with no site_id, and on two values for one site, attribute
  and year (one per site for an attribute that isn't yearly), as accept-reviews would load only one.

Batch 1's IDs were internal_facility_ids, which every consolidation rebuild renumbers, so only files
relabel.py has re-keyed to wastemap_id are converted: the workbook's Run_Config must say so.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .accept_reviews import ACCEPTED_VALUES_FILE, AUTO, SME, _text, corrected_as_held
from .arbitration import decision_key, is_year_exact, value_year
from .db_enums import FACILITY_STATUS_VALUES, WASTE_DEPTH_VALUES
from .input_loader import write_csv_records
from .relabel import RESOLVED_NAME, REVIEW_QUEUE_SHEET, RUN_CONFIG_SHEET, SITE_ID_KEY_SETTING
from .schema import ACCEPTED_VALUES_HEADERS, FACILITY_TYPE_ALLOWED, RESOLVED_HEADERS, REVIEW_QUEUE_HEADERS

RUN_ID = "batch1"
# Batch 1 was arbitrated on 6 October 2026, as its workbook's Run_Config records.
RUN_YEAR = 2026
WASTEMAP_ID = "wastemap_id"

# resolved.csv's values batch 1's rules accepted: one that agrees with, fills or outranks ours.
AUTO_VALIDATED = "Auto-validated"
ACCEPTED_RESOLUTIONS = {"Confirmed baseline", "Filled empty baseline", "Overrides baseline"}

# The decisions an SME records in Review_Queue's validation_status, read whatever their case.
VALIDATED = "Validated"
REJECTED = "Rejected"
NEEDS_REVIEW = "Needs review"
VALIDATION_STATUSES = (VALIDATED, REJECTED, NEEDS_REVIEW)

# Only an 'Outdated' rejection changes what loads: the correction is newer than the value's source.
# The SMEs typed other reasons freely, so they are not checked.
OUTDATED = "outdated"

LEFT_OUT_ATTRIBUTES = {"found_facility_name", "found_latitude", "found_longitude"}
COORDINATES_NOTE = re.compile(r"\s*coordinates? update", re.IGNORECASE)

ONE_CHOICE = {
    "facility_status": FACILITY_STATUS_VALUES,
    "facility_type": FACILITY_TYPE_ALLOWED,
    "waste_depth": WASTE_DEPTH_VALUES,
}


class ConversionError(ValueError):
    """Batch 1's files can't be converted as they stand."""


@dataclass(frozen=True)
class Conversion:
    values: list[dict[str, str]]
    # How many values came from each kind of row, for the summary.
    counts: dict[str, int]


def _spelled(attribute: str, value: str, where: str) -> str:
    """A one-choice answer spelled as the database lists it."""
    allowed = ONE_CHOICE.get(attribute)
    if allowed is None:
        return value
    by_folded = {choice.casefold(): choice for choice in allowed}
    if value.casefold() not in by_folded:
        raise ConversionError(f"{where}: {attribute} {value!r} is not one of {sorted(allowed)}.")
    return by_folded[value.casefold()]


def _decision(status: str, where: str) -> str:
    """A Review_Queue validation_status as VALIDATION_STATUSES spells it; blank stays blank."""
    if not status:
        return ""
    by_folded = {decision.casefold(): decision for decision in VALIDATION_STATUSES}
    if status.casefold() not in by_folded:
        raise ConversionError(f"{where}: validation_status {status!r} is not one of {list(VALIDATION_STATUSES)}.")
    return by_folded[status.casefold()]


def _accepted(row: dict[str, str], value: str, value_date: str, approved_by: str, review_id: str) -> dict[str, str]:
    year = value_year(value_date, RUN_YEAR)
    return {
        "run_id": RUN_ID,
        "site_id": row["site_id"],
        "site_name": row["site_name"],
        "country_iso3": row["country_iso3"],
        "attribute_name": row["attribute_name"],
        "value": _spelled(row["attribute_name"], value, review_id),
        "unit": row["resolved_unit"],
        "year": str(year),
        "is_year_exact": "TRUE" if is_year_exact(value_date, year) else "FALSE",
        "source_url": row["winning_source_url"],
        "source_tier": row["winning_source_tier"],
        "approved_by": approved_by,
        "reviewed_date": row["reviewed_date"],
        "review_id": review_id,
    }


def from_resolved(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The values batch 1's rules accepted. rows are resolved.csv's, in file order."""
    values = []
    for line, row in enumerate(rows, start=2):
        if row["validation_status"] != AUTO_VALIDATED or row["resolution"] not in ACCEPTED_RESOLUTIONS:
            continue
        if row["attribute_name"] in LEFT_OUT_ATTRIBUTES or not row["resolved_value"]:
            continue
        values.append(_accepted(row, row["resolved_value"], row["value_date"], AUTO, f"{RESOLVED_NAME} line {line}"))
    return values


def from_review_queue(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The values SMEs decided should load. rows are Review_Queue's, in sheet order.

    An SME's corrected_value is the right value whether they validated the row or rejected the
    search's answer, so it wins wherever it is given; a rejection without one loads nothing. A
    correction is read as accept-reviews reads one, and keeps the date of the value it corrects,
    unless the SME rejected that as outdated.
    """
    values = []
    for number, row in enumerate(rows, start=2):
        review_id = f"{REVIEW_QUEUE_SHEET} row {number}"
        decision = _decision(row["validation_status"], review_id)
        if decision not in (VALIDATED, REJECTED) or row["attribute_name"] in LEFT_OUT_ATTRIBUTES:
            continue
        corrected = row["corrected_value"]
        if COORDINATES_NOTE.match(corrected):
            corrected = ""
        if corrected:
            held, problem = corrected_as_held(row["attribute_name"], corrected)
            if problem:
                raise ConversionError(f"{review_id}: corrected_value {corrected!r} can't be read: {problem}")
            outdated = row["rejection_reason"].casefold() == OUTDATED
            value, value_date = held, "" if outdated else row["value_date"]
        elif decision == VALIDATED:
            value, value_date = row["resolved_value"], row["value_date"]
        else:
            continue
        if value:
            values.append(_accepted(row, value, value_date, row["reviewer"] or SME, review_id))
    return values


def require_loadable(values: list[dict[str, str]]) -> None:
    """Stop on a value with no site_id, or two for one site, attribute and year (one per site for an
    attribute that isn't yearly), naming the rows."""
    no_site = [value["review_id"] for value in values if not value["site_id"]]
    if no_site:
        raise ConversionError(f"{len(no_site)} value(s) have no site_id: {', '.join(no_site[:5])}.")
    by_key: dict[tuple, list[dict[str, str]]] = defaultdict(list)
    for value in values:
        by_key[decision_key(value["site_id"], value["attribute_name"], value["year"])].append(value)
    clashes = [
        f"site {site_id}, {attribute}{f' for {year}' if year else ''}: "
        + "; ".join(f"{value['value']!r} ({value['review_id']})" for value in rows)
        for (site_id, attribute, year), rows in by_key.items()
        if len(rows) > 1
    ]
    if clashes:
        raise ConversionError(
            f"{len(clashes)} site(s) would get two values for one attribute. Decide which one loads and "
            f"correct batch 1's review workbook: {' | '.join(clashes[:5])}"
        )


def convert(resolved: list[dict[str, str]], review_queue: list[dict[str, str]]) -> Conversion:
    """accepted_values.csv's rows for batch 1: resolved.csv's, then Review_Queue's, each in file order."""
    auto, sme = from_resolved(resolved), from_review_queue(review_queue)
    values = [*auto, *sme]
    require_loadable(values)
    return Conversion(values=values, counts={RESOLVED_NAME: len(auto), REVIEW_QUEUE_SHEET: len(sme)})


# --- reading batch 1's files ---------------------------------------------------------------------
def read_resolved(path: Path) -> list[dict[str, str]]:
    """resolved.csv's rows, each cell stripped. Its columns must be RESOLVED_HEADERS."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != RESOLVED_HEADERS:
            raise ConversionError(f"{path.name}'s columns are not batch 1's resolved.csv columns: {reader.fieldnames}")
        return [{column: (cell or "").strip() for column, cell in row.items()} for row in reader]


def _sheet_rows(sheet, expected: list[str]) -> list[dict[str, str]]:
    """A sheet's rows by header, each cell as text. A header is read without the spaces or tabs
    around it (the SMEs' copy has a tab after validation_status). A column with no header is skipped
    if it is empty and stops the conversion if anything is written in it; a missing, unexpected or
    repeated column stops it, as relabel.check_layout does."""
    rows = sheet.iter_rows(values_only=True)
    header = [_text(cell) for cell in next(rows, ())]
    missing = [column for column in expected if column not in header]
    unexpected = [column for column in header if column and column not in expected]
    repeated = sorted({column for column in header if column and header.count(column) > 1})
    if missing or unexpected or repeated:
        raise ConversionError(
            f"The {sheet.title} tab's columns differ from batch 1's: missing {missing}, unexpected {unexpected}, "
            f"repeated {repeated}."
        )
    records = []
    for number, cells in enumerate(rows, start=2):
        texts = [_text(cell) for cell in cells]
        if not any(texts):
            records.append({column: "" for column in expected})
            continue
        unheaded = [index + 1 for index, text in enumerate(texts) if text and (index >= len(header) or not header[index])]
        if unheaded:
            raise ConversionError(f"{sheet.title} row {number} has values under columns with no header: {unheaded}.")
        record = dict(zip(header, texts))
        records.append({column: record.get(column, "") for column in expected})
    # Trailing empty rows are not rows; an empty row between rows keeps its number.
    while records and not any(records[-1].values()):
        records.pop()
    return records


def read_workbook(path: Path) -> list[dict[str, str]]:
    """The reviewed workbook's Review_Queue rows, once its Run_Config says it is batch 1's, re-keyed
    to wastemap_id."""
    import openpyxl

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if RUN_CONFIG_SHEET not in workbook.sheetnames:
            raise ConversionError(
                f"{path.name} has no {RUN_CONFIG_SHEET} tab, so nothing says it was re-keyed to wastemap_id. "
                "Re-key it with scripts/relabel_to_wastemap_id.py first."
            )
        if REVIEW_QUEUE_SHEET not in workbook.sheetnames:
            raise ConversionError(f"{path.name} has no {REVIEW_QUEUE_SHEET} tab: it isn't batch 1's review workbook.")
        settings = {
            _text(row[0]): _text(row[1] if len(row) > 1 else None)
            for row in workbook[RUN_CONFIG_SHEET].iter_rows(min_row=2, values_only=True)
            if row and row[0]
        }
        if settings.get("run_id") != RUN_ID:
            raise ConversionError(f"{path.name} records run_id {settings.get('run_id')!r}, not {RUN_ID!r}.")
        if settings.get(SITE_ID_KEY_SETTING) != WASTEMAP_ID:
            raise ConversionError(
                f"{path.name} still names facilities by the internal_facility_ids batch 1 searched. "
                "Re-key it with scripts/relabel_to_wastemap_id.py first."
            )
        return _sheet_rows(workbook[REVIEW_QUEUE_SHEET], REVIEW_QUEUE_HEADERS)
    finally:
        workbook.close()


def convert_batch1(resolved_path: Path, workbook_path: Path, out_dir: Path) -> Conversion:
    """Write batch 1's accepted_values.csv into out_dir from its re-keyed resolved.csv and workbook."""
    conversion = convert(read_resolved(Path(resolved_path)), read_workbook(Path(workbook_path)))
    write_csv_records(Path(out_dir) / ACCEPTED_VALUES_FILE, conversion.values, ACCEPTED_VALUES_HEADERS)
    return conversion


def summary(conversion: Conversion) -> str:
    sites = {value["site_id"] for value in conversion.values}
    by_file = ", ".join(f"{count} from {name}" for name, count in conversion.counts.items())
    return f"{len(conversion.values)} values for {len(sites)} sites ({by_file})"
