"""Step 1 of docs/plans/2026-10-15-skip-unsearchable-names.md: measure what searching each class of
site name found, before any class is skipped. Offline: a fake run folder, a fake blob client."""
from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from waste_ai_search import name_yield as ny
from waste_ai_search.searchable_names import GENERIC, MINING, NAMED, NO_NAME, NOT_A_NAME, name_class


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("OpenStreetMap Landfill", NO_NAME),  # ingestion's filler for an OSM polygon with no name
        ("", NO_NAME),
        ("update the tag landuse after survey", NOT_A_NAME),
        ("https://www.dissercat.com/content/inzhenerno", NOT_A_NAME),
        ("https://openstreetcam.org/details", NOT_A_NAME),
        ("4000", NOT_A_NAME),
        ("domestic landfill", GENERIC),
        ("Landfill", GENERIC),
        ("Municipal Garbage Dump", GENERIC),
        ("Hartland Landfill", NAMED),
        ("Route 4000 landfill", NAMED),
        ("Blade", MINING),  # Russian отвал, a spoil heap, machine-translated
        ("Overburden Blade", MINING),
        ("Blade No5", MINING),
        ("Western Blades", MINING),
        ("Terrikon", MINING),
        ("Overburden Dump", MINING),
        ("Spoil heap", MINING),
        ("Tailings Pond", MINING),
        ("Tailings Landfill", NAMED),  # Brazil's rejeitos: leftover household waste, not mine tailings
        ("Controlled Tailings Landfill", NAMED),
        ("Hanson Quarry Landfill", NAMED),  # landfills in old quarries are real landfills
        ("Mine Road Landfill", NAMED),
        ("Bladensburg Landfill", NAMED),  # a whole word only
    ],
)
def test_each_name_falls_in_its_class(name, expected):
    assert name_class(name) == expected


def _write(path: Path, rows: list[dict], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


OSM = "osm_2022"


def _fake_run(run_dir: Path, manifest: dict | None = None) -> Path:
    _write(run_dir / "seed.csv", [
        {"site_id": "1", "site_name": "OpenStreetMap Landfill", "original_site_name": "", "country_iso3": "CAN", "contributing_data_sources": OSM},
        {"site_id": "2", "site_name": "Hartland Landfill", "original_site_name": "", "country_iso3": "CAN", "contributing_data_sources": OSM},
        {"site_id": "3", "site_name": "domestic landfill", "original_site_name": "", "country_iso3": "CAN", "contributing_data_sources": "osm_2022+gpw_2021"},
        {"site_id": "4", "site_name": "Brady Road Landfill", "original_site_name": "", "country_iso3": "CAN", "contributing_data_sources": "osm_2022+canada_ghgrp"},
        {"site_id": "5", "site_name": "Never searched", "original_site_name": "", "country_iso3": "CAN", "contributing_data_sources": OSM},
    ], ["site_id", "site_name", "original_site_name", "country_iso3", "contributing_data_sources"])
    _write(run_dir / "foundry_run_log.csv", [
        {"site_id": "1", "site_name": "OpenStreetMap Landfill", "country_iso3": "CAN", "status": "Succeeded", "web_searches": "21"},
        {"site_id": "2", "site_name": "Hartland Landfill", "country_iso3": "CAN", "status": "Succeeded after 1 tool retry(s)", "web_searches": "30"},
        {"site_id": "3", "site_name": "domestic landfill", "country_iso3": "CAN", "status": "Failed", "web_searches": "4"},
        {"site_id": "4", "site_name": "Brady Road Landfill", "country_iso3": "CAN", "status": "Skipped existing response", "web_searches": ""},
    ], ["site_id", "site_name", "country_iso3", "status", "web_searches"])
    _write(run_dir / "resolved.csv", [
        # a confirmation adds nothing new; a fill does
        {"site_id": "2", "attribute_name": "facility_status", "resolution": "Filled empty baseline", "resolved_value": "Active", "researcher_notes": ""},
        {"site_id": "2", "attribute_name": "found_latitude", "resolution": "Confirmed baseline", "resolved_value": "48.5", "researcher_notes": ""},
        {"site_id": "4", "attribute_name": "found_latitude", "resolution": "Confirmed baseline", "resolved_value": "49.8", "researcher_notes": ""},
        # finding the name we hold is finding a name, though not a new value
        {"site_id": "4", "attribute_name": "found_facility_name", "resolution": "Confirmed baseline", "resolved_value": "Brady Road Landfill", "researcher_notes": ""},
    ], ["site_id", "attribute_name", "resolution", "resolved_value", "researcher_notes"])
    _write(run_dir / "review_queue.csv", [
        {"site_id": "1", "searched_site_id": "1", "attribute_name": "found_facility_name", "resolution": "Conflict - needs review",
         "resolved_value": "Smalltown Landfill", "researcher_notes": ""},
        {"site_id": "1", "searched_site_id": "1", "attribute_name": "facility_type", "resolution": "Filled empty baseline",
         "resolved_value": "Not a Waste Facility", "researcher_notes": ""},
        {"site_id": "2", "searched_site_id": "2", "attribute_name": "found_longitude", "resolution": "Confirmed baseline",
         "resolved_value": "-123", "researcher_notes": ""},
        # Site 1's search found site 4's operator: credited to site 1, and filed under site 4.
        {"site_id": "4", "searched_site_id": "1", "attribute_name": "operator", "resolution": "Filled empty baseline",
         "resolved_value": "City of Brady", "researcher_notes": ""},
    ], ["site_id", "searched_site_id", "attribute_name", "resolution", "resolved_value", "researcher_notes"])
    if manifest is not None:
        folder = run_dir / "consolidation_snapshot"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(manifest))
    return run_dir


def test_each_searched_site_says_what_its_search_found(tmp_path):
    run = ny.load_run("batch1", ny.local_reader(_fake_run(tmp_path / "batch1")))
    rows = {row["site_id"]: row for row in ny.site_rows(run)}

    assert set(rows) == {"1", "2", "3", "4"}  # site 5 was never searched
    placeholder = rows["1"]
    assert (placeholder["name_class"], placeholder["source_group"]) == (NO_NAME, ny.MAP_ONLY)
    assert (placeholder["new_values_accepted"], placeholder["new_values_to_review"]) == (0, 3)
    assert placeholder["found_name"] and placeholder["filed_under_another_site"] == 1
    assert placeholder["not_a_waste_facility"]
    assert placeholder["web_searches"] == 21

    named = rows["2"]
    assert (named["new_values_accepted"], named["new_values_to_review"]) == (1, 0)  # confirmations don't count
    assert named["filed_under_another_site"] == 0
    assert rows["3"]["source_group"] == ny.MAP_ONLY and not rows["3"]["answered"]
    assert rows["4"]["source_group"] == ny.OTHER_SOURCES and rows["4"]["answered"]
    assert rows["4"]["web_searches"] == 0
    assert rows["4"]["new_values_to_review"] == 0  # its operator row was found by site 1's search
    assert rows["4"]["found_name"] and rows["4"]["new_values_accepted"] == 0
    assert not named["found_name"]


def test_a_run_with_found_values_is_measured_from_them(tmp_path):
    """Since step 2 of the approve-sources plan a run's values are in found_values.csv, every one
    filed under the site searched: an auto-approved value counts as accepted, one for SME review as
    to review, and a source naming the facility as a name found.

    End to end: a "domestic landfill" search finds a permit for Brady Road Landfill, 40 km away,
    which states its coordinates, and the council's page, which gives none. The permit goes to an
    SME, more than 5 km away; the council's page is approved.
    """
    from waste_ai_search.arbitrate import run_arbitration
    from waste_ai_search.input_loader import write_csv_records
    from waste_ai_search.run_context import PipelineConfig
    from waste_ai_search.seed_source import seed_headers

    run_dir = tmp_path / "run"

    def seed(sid, name, lat, lon):
        return {"facility_id": sid, "site_id": sid, "internal_facility_id": sid, "year": "2022", "site_name": name,
                "facility_name": name, "country_iso3": "CAN", "iso3c_plus": "CAN", "latitude": lat, "longitude": lon,
                "contributing_data_sources": "osm_2022", "reference_year": "2022"}

    write_csv_records(run_dir / "seed.csv", [
        seed("7", "domestic landfill", "50.2", "-97.5"), seed("8", "Brady Road Landfill", "49.7", "-97.2"),
    ], seed_headers())
    _write(run_dir / "foundry_run_log.csv", [
        {"site_id": "7", "site_name": "domestic landfill", "country_iso3": "CAN", "status": "Succeeded", "web_searches": "4"},
    ], ["site_id", "site_name", "country_iso3", "status", "web_searches"])
    permit = {"url": "https://winnipeg.example.ca/brady-road", "source_title": "Brady Road permit",
              "publisher": "Manitoba Environment", "source_type": "Permit or registry", "publication_date": "2024-03-01",
              "facility_name_in_source": "Brady Road Resource Management Facility",
              "stated_address": "", "stated_coordinates": "49.7012, -97.2034",
              "values": [{"attribute_name": "operator", "value": "City of Winnipeg", "value_basis": "Direct",
                          "confidence_score": "High", "value_date": "2024", "evidence_summary": "Names the operator."}]}
    council = {**permit, "url": "https://winnipeg.example.ca/landfill", "stated_coordinates": "",
               "values": [{**permit["values"][0], "attribute_name": "opening_year", "value": "1973"}]}
    raw = run_dir / "raw_foundry_responses"
    raw.mkdir()
    (raw / "site_7.json").write_text(json.dumps({"site_id": "7", "sources": [permit, council]}))
    run_arbitration(PipelineConfig(input_csv=None, run_dir=run_dir, run_id="run", dataset_version="v"))

    run = ny.load_run("run", ny.local_reader(run_dir))
    # Nothing is approved automatically (key-values plan): both wait on an SME.
    assert [(row["site_id"], row["attribute_name"]) for row in run.review] == [("7", "operator"), ("7", "opening_year")]
    assert run.resolved == []
    [row] = ny.site_rows(run)
    assert row["site_id"] == "7"
    assert (row["new_values_accepted"], row["new_values_to_review"], row["filed_under_another_site"]) == (0, 2, 0)
    assert row["found_name"]


def test_the_summary_compares_each_class_with_named_sites_from_the_same_sources(tmp_path):
    run = ny.load_run("batch1", ny.local_reader(_fake_run(tmp_path / "batch1")))
    summary = {(row["source_group"], row["name_class"]): row for row in ny.summarize(ny.site_rows(run))}

    no_name = summary[(ny.MAP_ONLY, NO_NAME)]
    assert (no_name["sites_searched"], no_name["sites_with_new_value"], no_name["new_value_rate"]) == (1, 1, 1.0)
    assert no_name["queries_per_new_value"] == 7.0  # 21 queries, 3 new values
    assert no_name["rate_vs_named"] == 1.0  # named map-only site 2 also found something
    assert no_name["verdict"] == "too few to judge"
    generic = summary[(ny.MAP_ONLY, GENERIC)]
    assert (generic["sites_searched"], generic["sites_answered"], generic["new_value_rate"]) == (1, 0, None)
    assert summary[(ny.MAP_ONLY, NAMED)]["verdict"] == "comparison"
    assert (ny.OTHER_SOURCES, NO_NAME) not in summary  # empty groups are left out


def _stats(answered=40, rate=0.1, validated=0, rejected=0, wrong=0):
    return {"sites_answered": answered, "new_value_rate": rate, "sme_validated": validated,
            "sme_rejected": rejected, "sme_wrong_facility": wrong}


def test_the_bar():
    assert ny.verdict(_stats(rate=0.09), named_rate=0.2, is_named=False) == "below the bar"
    assert ny.verdict(_stats(rate=0.10), named_rate=0.2, is_named=False) == "clears the bar"
    assert ny.verdict(_stats(answered=29, rate=0.0), named_rate=0.2, is_named=False) == "too few to judge"
    wrong = ny.verdict(_stats(rate=0.3, validated=2, rejected=5, wrong=4), named_rate=0.2, is_named=False)
    assert wrong.startswith("below the bar: SMEs rejected most")
    assert ny.verdict(_stats(rate=0.3), named_rate=None, is_named=False) == "no named sites to compare with"
    # Named sites were answered and none got a new value: the class is compared, not left out.
    assert ny.verdict(_stats(rate=0.0), named_rate=0.0, is_named=False) == "clears the bar"


def test_sme_decisions_come_from_the_reviewed_workbook(tmp_path):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Review_Queue"
    sheet.append(["site_id", "searched_site_id", "attribute_name", "validation_status", "rejection_reason"])
    sheet.append(["1", "1", "found_facility_name", "Rejected", "Wrong facility"])
    sheet.append(["1", "1", "facility_type", "Validated", ""])
    sheet.append(["2", "2", "found_longitude", "Needs review", ""])  # undecided
    # Since build step 5 a wrong facility says which kind; both count. Credited to the search.
    sheet.append(["4", "1", "operator", "Rejected", "Wrong facility - another site in our database"])
    sheet.append([None, None, None, None, None])
    path = tmp_path / "batch1_review.xlsx"
    workbook.save(path)

    run = ny.load_run("batch1", ny.local_reader(_fake_run(tmp_path / "batch1")))
    run.sme = ny.read_review_workbook(path)
    rows = {row["site_id"]: row for row in ny.site_rows(run)}

    assert len(run.sme) == 4
    assert (rows["1"]["sme_validated"], rows["1"]["sme_rejected"], rows["1"]["sme_wrong_facility"]) == (1, 2, 2)
    assert rows["4"]["sme_rejected"] == 0
    assert (rows["2"]["sme_validated"], rows["2"]["sme_rejected"]) == (0, 0)
    assert ny.read_review_workbook(tmp_path / "missing.xlsx") is None


def test_sme_decisions_come_from_a_site_review_tab_since_the_approve_sources_plan(tmp_path):
    """One row per site-source pair: Correct site is validated; Different site and New site are the
    wrong facility; Junk is rejected for another reason; a blank decision is undecided."""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Site_Review"
    sheet.append(["review_id", "site_id", "decision", "other_site_id"])
    sheet.append(["WAIREV-1-a", "1", "Correct site", None])
    sheet.append(["WAIREV-1-b", "1", "different site", 4])
    sheet.append(["WAIREV-1-c", "1", "New site", None])
    sheet.append(["WAIREV-1-d", "1", "Junk", None])
    # Different site needn't say which of ours (4 December): still the wrong facility.
    sheet.append(["WAIREV-1-e", "1", "Different site", None])
    sheet.append(["WAIREV-2-a", "2", None, None])
    path = tmp_path / "run_review.xlsx"
    workbook.save(path)

    run = ny.load_run("batch1", ny.local_reader(_fake_run(tmp_path / "batch1")))
    run.sme = ny.read_review_workbook(path)
    rows = {row["site_id"]: row for row in ny.site_rows(run)}
    assert (rows["1"]["sme_validated"], rows["1"]["sme_rejected"], rows["1"]["sme_wrong_facility"]) == (1, 4, 3)
    reasons = [row["rejection_reason"] for row in run.sme]
    assert reasons[1] == "Wrong facility - another site in our database" and reasons[4] == "Wrong facility - not ours"
    assert (rows["2"]["sme_validated"], rows["2"]["sme_rejected"]) == (0, 0)


def test_a_run_that_was_never_arbitrated_is_refused(tmp_path):
    run_dir = _fake_run(tmp_path / "r")
    (run_dir / "resolved.csv").unlink()
    with pytest.raises(FileNotFoundError, match="resolved.csv"):
        ny.load_run("r", ny.local_reader(run_dir))


def test_the_run_reports_whether_its_seed_blended_consolidation_runs(tmp_path):
    blended = ny.load_run("b", ny.local_reader(_fake_run(tmp_path / "b", {"consolidation_run_ids": ["x", "y"]})))
    assert "a blend of 2 runs: x, y" in ny.describe_run(blended)
    unrecorded = ny.load_run("c", ny.local_reader(_fake_run(tmp_path / "c")))
    assert "not recorded" in ny.describe_run(unrecorded)


class _Blob:
    def __init__(self, data):
        self.data = data

    def readall(self):
        return self.data


def test_blob_runs_are_listed_by_folder_and_read_into_memory():
    from azure.core.exceptions import ResourceNotFoundError

    class _Client:
        def walk_blobs(self, name_starts_with, delimiter):
            assert (name_starts_with, delimiter) == ("outputs/runs/", "/")
            return [SimpleNamespace(name="outputs/runs/batch1/"), SimpleNamespace(name="outputs/runs/pilot10/")]

        def download_blob(self, name):
            if name == "outputs/runs/batch1/seed.csv":
                return _Blob(b"site_id\n1\n")
            raise ResourceNotFoundError("missing")

    client = _Client()
    assert ny.list_blob_runs(client) == ["batch1", "pilot10"]
    read = ny.blob_reader(client, "batch1")
    assert read("seed.csv") == b"site_id\n1\n"
    assert read("resolved.csv") is None


def test_the_forecast_selects_sites_as_each_batch_would():
    sites = [
        {"site_id": "1", "site_name": "OpenStreetMap Landfill", "country_iso3": "CAN"},
        {"site_id": "2", "site_name": "Hartland Landfill", "country_iso3": "CAN"},
        {"site_id": "3", "site_name": "OpenStreetMap Landfill", "country_iso3": "MEX"},
        {"site_id": "4", "site_name": "OpenStreetMap Landfill", "country_iso3": "USA"},  # excluded by default
        {"site_id": "5", "site_name": "domestic landfill", "country_iso3": "UKR"},  # the last batch
    ]
    rows = ny.forecast(sites, {NO_NAME: 10.0}, fallback=20.0, cost_per_1000_queries=14.0)
    table = {(row["batch"], row["name_class"]): row for row in rows}

    assert table[(1, NO_NAME)]["sites"] == 1 and table[(1, NAMED)]["sites"] == 1
    assert table[(3, NO_NAME)]["sites"] == 1
    assert sum(row["sites"] for row in rows if row["batch"] == 4) == 0  # USA is in no batch's search
    assert table[(6, GENERIC)]["sites"] == 1
    assert table[(1, NO_NAME)]["est_bing_queries"] == 10
    assert table[(6, GENERIC)]["est_bing_queries"] == 20  # no measurement for the class: the average
    assert table[(6, GENERIC)]["est_cost_usd"] == 0.28


def test_the_script_measures_a_run_folder_and_writes_its_csvs(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location(
        "measure_name_yield", Path(__file__).resolve().parents[1] / "scripts" / "measure_name_yield.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    run_dir = _fake_run(tmp_path / "runs" / "batch1", {"consolidation_run_ids": ["x"]})
    out = tmp_path / "out"
    code = script.main(["--run-dir", str(run_dir), "--no-forecast", "--review-dir", str(tmp_path), "--out-dir", str(out)])

    assert code == 0
    printed = capsys.readouterr().out
    assert "Run batch1: 4 sites searched; no reviewed workbook with a Review_Queue or Site_Review tab found." in printed
    assert "Consolidation run its seed read: x (the only run in the table)." in printed
    assert "Sites from OSM or Global Plastic Watch only" in printed
    assert (out / "batch1_sites.csv").exists()
    with (out / "summary.csv").open(newline="", encoding="utf-8") as handle:
        summary = list(csv.DictReader(handle))
    assert {row["name_class"] for row in summary} == {NO_NAME, GENERIC, NAMED}


def _forecast_script(monkeypatch, tmp_path, *argv):
    """The script's forecast, run against fake seed sites; returns what it printed."""
    import waste_ai_search.seed_source as seed_source

    spec = importlib.util.spec_from_file_location(
        "measure_name_yield", Path(__file__).resolve().parents[1] / "scripts" / "measure_name_yield.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    sites = [{"site_id": "5", "site_name": "domestic landfill", "country_iso3": "UKR"}]
    monkeypatch.setattr(seed_source, "load_seed_sites", lambda: sites)
    every_site = [{"name_class": GENERIC, "web_searches": 20}]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        script.forecast(every_site, script.parse_args(list(argv)), tmp_path)
    return out.getvalue()


def test_a_price_of_zero_is_used_as_given(monkeypatch, tmp_path):
    printed = _forecast_script(monkeypatch, tmp_path, "--cost-per-1000-queries", "0")
    assert "At $0 per 1,000 Bing queries" in printed
    with (tmp_path / "forecast.csv").open(newline="", encoding="utf-8") as handle:
        assert {row["est_cost_usd"] for row in csv.DictReader(handle)} == {"0.0"}


def test_the_printed_forecast_shows_cents_as_forecast_csv_holds_them(monkeypatch, tmp_path):
    printed = _forecast_script(monkeypatch, tmp_path, "--cost-per-1000-queries", "14")
    assert "generic label 1 (~$0.28)" in printed  # 20 queries at $14 per 1,000


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("", "empty name"),
        ("OpenStreetMap Landfill", "ingestion's filler for an unnamed OSM polygon"),
        ("https://openstreetcam.org/details", "a URL"),
        ("4000", "a bare number"),
        ("update the tag landuse after survey", "a survey note"),
        ("domestic landfill", "a listed generic phrase"),
        ("Garbage dump", "only words for a kind of site, such as landfill, dump, basurero, relleno sanitario, municipal"),
        ("Municipal Landfill", "only words for a kind of site, such as landfill, dump, basurero, relleno sanitario, municipal"),
        ("NO NAME", "says it has no name"),
        ("Municipal Landfill North", ""),  # "north" says which one: named
    ],
)
def test_each_skippable_name_says_which_rule_it_tripped(name, reason):
    from waste_ai_search.searchable_names import name_reason

    assert name_reason(name)[1] == reason


def test_the_listing_names_every_site_a_batch_would_skip():
    sites = [
        {"site_id": "1", "site_name": "OpenStreetMap Landfill", "country_iso3": "CAN", "latitude": "49.1", "longitude": "-123.2"},
        {"site_id": "2", "site_name": "Hartland Landfill", "country_iso3": "CAN"},
        {"site_id": "3", "site_name": "domestic landfill", "country_iso3": "CAN"},
        {"site_id": "4", "site_name": "OpenStreetMap Landfill", "country_iso3": "USA"},  # never searched
        {"site_id": "5", "site_name": "4000", "country_iso3": "SVK"},
    ]
    selections = ny.batch_selections(sites)
    rows = ny.skip_candidates(selections)

    assert [(row["batch"], row["site_id"], row["name_class"]) for row in rows] == [
        (1, "1", NO_NAME), (1, "3", GENERIC), (6, "5", NOT_A_NAME),
    ]
    assert rows[0]["map"] == "https://www.google.com/maps/search/?api=1&query=49.1,-123.2"
    assert rows[1]["map"] == ""
    text = ny.format_skip_candidates(selections, rows)
    assert "Most common no name names (1 sites, 1 different names):" in text
    assert "domestic landfill" in text


@pytest.mark.parametrize(
    ("name", "original", "expected"),
    [
        ("Northern dump", "Отвал Северный", MINING),  # the translation hid it; the original didn't
        ("Waste heap", "Відвал шахти 5", MINING),
        ("Northern dump", "Свалка Северная", NAMED),  # свалка is a household-waste dump: kept
        ("Polygon TBO", "", GENERIC),  # полигон ТБО, "MSW landfill", transliterated
        ("Halde 186", "", MINING),  # a German mining heap
        ("Eduardschachthalde", "", MINING),
        ("Kaliberg", "", MINING),  # a potash tip
        ("Former rubbish dump/gravel pit", "ehem. Müllhalde/Kiesgrube", NAMED),  # a rubbish heap isn't mining
        ("Pasha", "pasa", MINING),  # Turkish mine waste, machine-translated
    ],
)
def test_the_original_name_is_checked_for_mining_words(name, original, expected):
    assert name_class(name, original) == expected


@pytest.mark.parametrize(
    ("name", "original", "expected"),
    [
        # Batch 4: Russian names, as OSM's mappers wrote and machine translation rendered them.
        ("MSW landfill", "Полигон ТКО", GENERIC),
        ("Spontaneous dump", "Стихийная свалка", GENERIC),
        ("Former landfill", "Бывшая свалка", GENERIC),
        ("Landfill(inactive)", "Свалка(недейств.)", GENERIC),
        ("MSW landfill (CLOSED)", "Полигон ТБО ( ЗАКРЫТ)", GENERIC),
        ("Woodworking waste", "Отходы деревообработки", GENERIC),
        ("Litter storage", "Пометохранилище", GENERIC),  # poultry manure
        ("Unauthorized landfill", "Несанкционированная свалка", GENERIC),
        ("Map 4", "4-я карта", NOT_A_NAME),
        ("Section No1", "секция №1", NOT_A_NAME),
        ("clarify what exactly it is", "", NOT_A_NAME),
        ("And what is being recycled here, garbage into garbage?", "", NOT_A_NAME),
        ("L", "л", NOT_A_NAME),
        ("проспект Тракторостроителей", "", NOT_A_NAME),
        ("Самарское шоссе", "", NOT_A_NAME),
        ("Solid waste landfill \"Yadrovo\"", "Полигон ТБО \"Ядрово\"", NAMED),
        ("Tula City Landfill", "Тульская городская свалка", NAMED),
        ("Rostovsky village", "с/п Ростовский", NAMED),
        ("Михайловка", "", NAMED),  # a village: a place to search by
        ("Central landfill", "Центральная свалка", NAMED),  # says which one
        # Turkish
        ("Solid Waste Facility", "Katı Atık Tesisi", GENERIC),
        ("Fill Area", "Dolgu Alanı", GENERIC),
        ("Waste Storage Area", "Atık Depolama Alanı", GENERIC),
        ("Sivas Garbage Collection Center", "Sivas Çöp Toplama Merkezi", NAMED),
        # German, translated or not
        ("Excavated landfill", "Erdaushubdeponie", GENERIC),
        ("ehem. Deponie", "", GENERIC),
        ("Erdmassendeponie", "", GENERIC),
        ("Städt. Deponie", "", GENERIC),
        ("Wertstoffhof", "", GENERIC),
        ("Deponie Brandholz", "", NAMED),
        ("Bauschuttdeponie Hemau", "", NAMED),
        ("Landfill East", "Mülldeponie Ost", NAMED),
    ],
)
def test_batch_4s_names_are_sorted_like_batch_3s(name, original, expected):
    assert name_class(name, original) == expected


@pytest.mark.parametrize(
    ("name", "original", "expected"),
    [
        # Batch 5. French names mostly reach us untranslated: 36 sites are just this.
        ("Installation de stockage de déchets non dangereux", "", GENERIC),
        ("Non-hazardous waste storage facility", "Installation de stockage de déchets non dangereux", GENERIC),
        ("Centre d'enfouissement technique", "", GENERIC),
        ("Ancienne décharge", "", GENERIC),
        ("Ancienne Décharge Municipale", "", GENERIC),
        ("Ancienne décharge de Cheppy", "", NAMED),
        ("C.E.T. 3", "", GENERIC),
        ("Décharge", "", GENERIC),
        ("Installation de Stockage des Déchets Non Dangereux (ISDND)", "", GENERIC),
        ("ISDND de Saint-Maximin", "", NAMED),
        ("Nuillé-le-Jalais landfill", "Centre d'enfouissement de Nuillé-le-Jalais", NAMED),
        ("SUEZ RV NORD EST", "", NAMED),  # an operator and a region: something to search by
        ("SICTOM de la région de Château-Thierry", "", NAMED),
        # The coal tips of the Nord and Pas-de-Calais.
        ("Terril 94", "", MINING),
        ("Terrils Jumeaux 74 (11 - 19 de Lens Ouest)", "", MINING),
        ("Terril 217 (Archbishop)", "Terril 217 (Archevêque)", MINING),
        # Italian, translated
        ("LANDFILL FOR NON-HAZARDOUS WASTE", "DISCARICA PER RIFIUTI NON PERICOLOSI", GENERIC),
        ("LANDFILL PLANT FOR SPECIAL NON-HAZARDOUS WASTE", "IMPIANTO DI DISCARICA DI RIFIUTI SPECIALI NON PERICOLOSI", GENERIC),
        ("Aggregate landfill", "Discarica inerti", GENERIC),
        ("Ecological Area", "Area Ecologica", GENERIC),
        ("Confidential", "", NO_NAME),
        ("Casoni landfill", "Discarica Casoni", NAMED),
        ("Gesteco S.P.A.", "", NAMED),
        ("Disposal South", "Smaltimenti Sud", NAMED),  # a direction says which site
        # Spanish, Catalan and Basque
        ("NON-HAZARDOUS WASTE LANDFILL (FACILITY 2)", "VERTEDERO DE RESIDUOS NO PELIGROSOS (INSTALACIÓN 2)", GENERIC),
        ("Closed in 1992", "", NOT_A_NAME),
        ("Dipòsit de residus de la construcció", "", GENERIC),
        ("DIPOSIT CONTROLAT DE TARREGA", "", NAMED),
        ("Vertedero Sur", "", NAMED),
        # Polish: składowisko and wysypisko are waste sites; hałda and zwałowisko are spoil heaps.
        ("Nieczynne wysypisko", "", GENERIC),
        ("Inoperative landfill", "Nieczynne składowisko odpadów", GENERIC),
        ("Landfill for non-hazardous and inert waste", "Składowisko odpadów innych niż niebezpieczne i obojętne", GENERIC),
        ("Municipal Waste Management Plant", "Miejski Zakład Gospodarowania Odpadami", GENERIC),
        ("Former landfill (Currently PSZOK)", "Dawne wysypisko śmieci (Obecnie PSZOK)", GENERIC),
        ("Closed, reclaimed", "Nieczynne, zrekultywowane", NOT_A_NAME),
        ("Hałda Szarlota", "", MINING),
        ("zwałowisko węgla", "", MINING),
        ("Smolnica Dump", "Zwałowisko Smolnica", MINING),
        ("Municipal waste landfill in Nowy Sącz", "Składowisko odpadów komunalnych w Nowym Sączu", NAMED),
        ("ANWIL S.A.", "", NAMED),
        # Indonesian and Chinese
        ("TPA", "", GENERIC),
        ("TPA Puuwatu", "", NAMED),
        ("Landfill No. 1 (mothballed)", "第一生活垃圾填埋场(已封存)", GENERIC),
        ("Stabilize the landfill", "安定垃圾填埋场", NAMED),  # Anding, mistranslated: still a word to go on
        # An apostrophe parts only a French or Italian elision; other names keep theirs.
        ("Na'an landfill", "מטמנת נען", NAMED),
        ("O'Brien Landfill", "", NAMED),
        ("Center Point Landfill", "", NAMED),
    ],
)
def test_batch_5s_names_are_sorted_like_batch_4s(name, original, expected):
    assert name_class(name, original) == expected


@pytest.mark.parametrize(
    ("name", "original", "expected"),
    [
        # Batches 2 and 6, from the 23 October seed. Untranslated Waste Atlas and E-PRTR names.
        ("Groapă de gunoi", "", GENERIC),  # Romanian, a garbage pit
        ("Groapa de gunoi ecologică", "", GENERIC),
        ("Depozit de deșeuri", "", GENERIC),  # Moldova
        ("Gunoiște", "", GENERIC),
        ("Depo", "", GENERIC),  # Bulgaria, in Latin letters
        ("Depo za neopasni otpadatsi", "", GENERIC),
        ("Regionalno depo za neopasni otpadatsi za obshtinite", "", GENERIC),
        ("Regionalno depo za neopasni otpadatsi za obshtinite Pernik, Radomir", "", NAMED),
        ("Deponija d.o.o.", "", GENERIC),
        ("Décharge publique", "", GENERIC),  # Algeria
        ("Décharge publique C.E.T", "", GENERIC),
        ("Décharge margine", "", GENERIC),  # Tunisia: olive mills' waste
        ("Lixeira", "", GENERIC),  # Angola
        ("Botadero municipal", "", GENERIC),
        ("Botadero de Chuquicamata", "", NAMED),
        ("Reststoffdeponie", "", GENERIC),  # a word ending in one for a landfill is one
        ("Reststoffdeponie Graschnitz", "", NAMED),
        ("Ehem. PWA-Betriebsdeponie", "", NAMED),  # but not across a hyphen: PWA is the firm
        ("Avfallsanläggning", "", GENERIC),
        ("LÖT  AVFALLSANLÄGGNING", "", NAMED),
        ('Deponia "Isen Shabani"', "", NAMED),  # Kosovo
        # Translations: Romanian rampă became "ramp", Spanish basurero "Trash can", Algeria's Arabic
        # public dump "General dispenser".
        ("HOUSEHOLD WASTE RAMP", "RAMPA DE DESEURI MENAJERE", GENERIC),
        ("CITY GARBAGE RAMP", "RAMPA DE GUNOI ORASENEASCA", GENERIC),
        ("Trash can", "Basurero", GENERIC),
        ("Illegal trash can", "Нелегальний смітник", GENERIC),
        ("Trash can of San Pedro", "", NAMED),
        ("General dispenser", "مفرغة عمومية", GENERIC),
        ("Technical Landfill of Waste", "الردم التقني للنفايات", GENERIC),
        ("Rural landfill", "Сільське сміттєзвалище", GENERIC),
        ("Disused landfill", "Stillgelegte Mülldeponie", GENERIC),
        ("MSW sorting station", "Станция сортировки ТКО", GENERIC),
        ("Solid Waste Transfer Yard", "Patio de Transferencia de Desechos Sólidos", GENERIC),
        ("Final disposal site for general waste", "一般廃棄物の最終処分場", GENERIC),
        ("Central landfill", "Центральне сміттєзвалище", NAMED),  # says which site, as North does
        ("Stara Zagora Landfill", "", NAMED),  # "stara" (old) beside a town still names it
        # Mining and mine owners.
        ("Battle Dump", "Slag Dump", MINING),  # the original's English word, mistranslated
        ("Durban Navigation Collieries - Discard Dump", "", MINING),
        ("Haldă Steril", "", MINING),
        ("zgură", "", MINING),
        ("Dump No.9", "Odval č.9", MINING),
        ("Relave Talabre", "", MINING),
        ("Кучное выщелачивание", "", MINING),
        ("Owned by Kaolin AD", "", NOT_A_NAME),
        ('Owned by "Asarel Medet"', "", NOT_A_NAME),
        # The 15 December seed's new sites.
        ("Discharge", "Décharge", GENERIC),  # Belgium's French "Décharge", translated
        ("Ancienne discharge", "Ancienne décharge", GENERIC),
        ("Discharge de Mont-Saint-Guibert", "", NAMED),
        ("Mineral landfill", "Mineralstoffdeponie", GENERIC),
        ("Chemical waste landfill.", "Skládka chemického odpadu.", GENERIC),
        ("Deșeuri chimice", "", GENERIC),
        ("Depozit temporar deșeuri", "", GENERIC),
        ("Settling tanks", "", GENERIC),
        ("Bassin Margine", "", GENERIC),  # Tunisia: an olive mill's wastewater pond
        ("Ecocentro", "", GENERIC),  # Portugal: a recycling drop-off
        ("Ecocentro de Évora", "", NAMED),
        ("geometry is estimated from imagery.", "", NOT_A_NAME),  # Philippines
        ("Closed for rehabilitation", "", NOT_A_NAME),  # South Africa: a state note
        ("Disused like all trash landfills in Switzerland", "", NOT_A_NAME),
        ("GLAVNA", "", GENERIC),  # Serbian: "main"
        ("PREDIO", "", GENERIC),
        ("XYTA", "", GENERIC),  # ΧΥΤΑ in Latin letters
        ("Gunoieriște", "", GENERIC),
        ("Altstoffsammelzentrum", "", GENERIC),
        ("Grünkompostierungsanlage", "", GENERIC),
        ("tires, plastics, big trash", "", GENERIC),
        ("Landfill-Complex", "Свалка -Комплекс", GENERIC),
        ("Ex-Warehouse", "مخزن سابق", GENERIC),
        ("Technical services of the city", "technické služby města", GENERIC),
        ("sandpit", "pískovna", GENERIC),
        ("Oatslie Sandpit Landfill Site, Roslin", "", NAMED),  # a landfill in an old sandpit
        ("Primary leaching", "Primääriliuotus", MINING),  # Finland: a mine's leach heap
        ("Roaster", "Pasuteläjä", MINING),
        ("Phosphate forest", "Фосфатна гора", MINING),
        ("ІнГОК", "", MINING),  # Ukraine: a mining and processing combine
        ("шахта №21 Вознесенского рудника", "", MINING),
        ("Tar pit Vasse", "Teerput Vasse", MINING),
        ("Dredging sludge depot IJsseloog", "Baggerspeciedepot IJsseloog", MINING),
        ("Selinevej Slaggeplads", "", MINING),
        ("Fosta Haldina Bocșa", "", MINING),
    ],
)
def test_batch_2_and_6_names_are_sorted_like_batch_5s(name, original, expected):
    assert name_class(name, original) == expected


def test_a_site_known_not_to_be_municipal_is_skipped_whatever_its_name():
    """Ingestion #379's reviewers found mine dumps and sludge fields among OSM's landfills; our seed
    may also type a site so. A municipal-waste model leaves them out, so searching them is wasted."""
    from waste_ai_search.searchable_names import NOT_MUNICIPAL, skip_not_municipal

    sites = [
        {"site_id": "12123", "site_name": "Preobrazhenka", "country_iso3": "RUS"},
        {"site_id": "2", "site_name": "Some Slag Heap Landfill", "country_iso3": "DEU", "facility_type": "Non-Municipal Waste Landfill"},
        {"site_id": "3", "site_name": "Coal yard", "country_iso3": "CHN", "facility_type": "Not a Waste Facility"},
        {"site_id": "4", "site_name": "Kirov landfill", "country_iso3": "RUS", "facility_type": "Dumpsite"},
    ]
    kept, skipped = skip_not_municipal(sites, reviewed={"12123": "Non-Municipal Waste Landfill"})
    assert [site["site_id"] for site in kept] == ["4"]
    assert [(row["site_id"], row["name_class"]) for row in skipped] == [
        ("12123", NOT_MUNICIPAL), ("2", NOT_MUNICIPAL), ("3", NOT_MUNICIPAL),
    ]
    assert skipped[0]["reason"] == "reviewed as Non-Municipal Waste Landfill (data/not_municipal_sites.csv)"
    assert skipped[1]["reason"] == "our seed types it Non-Municipal Waste Landfill"


def test_the_reviewed_list_holds_ingestion_379s_non_municipal_sites():
    from waste_ai_search.searchable_names import reviewed_not_municipal

    reviewed = reviewed_not_municipal()
    assert reviewed["12123"] == "Non-Municipal Waste Landfill"  # Samara's sewage sludge fields
    assert reviewed["13128"] == "Not a Waste Facility"
    assert set(reviewed.values()) == {"Non-Municipal Waste Landfill", "Not a Waste Facility"}
