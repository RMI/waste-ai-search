"""Re-keying accepted_values.csv to a later consolidation run's site ids (rekey.py).

Dev's rebuild of 15 December 2026 reassigned the ids above 18890, so batches 1, 4 and 5's
approved values name the wrong sites until re-keyed.
"""
from __future__ import annotations

import csv
import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from waste_ai_search.accept_reviews import ACCEPTED_VALUES_FILE
from waste_ai_search.found_values import FOUND_VALUES_FILE
from waste_ai_search.input_loader import write_csv_records
from waste_ai_search.rekey import (
    BY_DISTANCE,
    BY_KEPT_ID,
    BY_NAME,
    BY_OVERRIDE,
    BY_SEARCHED_RECORD,
    NEW_ID,
    REPORT_NAME,
    SAME_ID,
    SPLIT,
    UNMAPPED,
    UNRESOLVED,
    RelabelError,
    rekey_run,
)
from waste_ai_search.schema import ACCEPTED_VALUES_HEADERS

OLD_LINKAGE, NEW_LINKAGE = "7a52ddae-old", "84b354aa-new"
OUT = "rekeyed_84b354aa"
EPRTR, OSM = "eprtr_2022", "osm_2022"


def site(site_id, name, lat=50.0, lon=8.0, iso3="DEU", searched=EPRTR):
    """A seed row, whose name and point came from the `searched` source's record."""
    return {
        "site_id": site_id, "site_name": name, "country_iso3": iso3, "latitude": str(lat), "longitude": str(lon),
        "attribute_sources": "; ".join(
            f"{attribute}@{searched}" for attribute in ("found_facility_name", "found_latitude", "found_longitude")
        ) + f"; area_square_meters@{OSM}",
    }


def consolidation(folder: Path, linkage: str, sites: dict) -> Path:
    """A run folder seeded from a consolidation: each site's seed row, and its source records."""
    snapshot = folder / "consolidation_snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    rows = [row for row, _records in sites.values()]
    write_csv_records(folder / "seed.csv", rows, list(rows[0]))
    (snapshot / "manifest.json").write_text(
        json.dumps({"consolidation_run": {"run_id": f"consolidation of {linkage}", "entity_linkage_run_id": linkage}})
    )
    with gzip.open(snapshot / "entity_linkage.crosswalk.csv.gz", "wt", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["wastemap_id", "data_source", "facility_id", "entity_linkage_run_id"])
        writer.writerows([site_id, *record, linkage] for site_id, (_row, records) in sites.items() for record in records)
    return folder


def accepted(site_id, attribute="opening_year", value="1990", year="1990", tier="Tier 3", review="", exact="TRUE"):
    return {
        "run_id": "batch4", "site_id": site_id, "site_name": f"old {site_id}", "country_iso3": "DEU",
        "attribute_name": attribute, "value": value, "unit": "", "year": year, "is_year_exact": exact,
        "source_url": f"https://news.example/{site_id}", "source_tier": tier, "approved_by": "Jyoti",
        "reviewed_date": "2026-11-24", "review_id": review or f"WAIREV-{site_id}-abc",
    }


def make(tmp_path, old: dict, new: dict, values=(), found=()):
    run_dir = consolidation(tmp_path / "batch4", OLD_LINKAGE, old)
    if values:
        write_csv_records(run_dir / ACCEPTED_VALUES_FILE, list(values), ACCEPTED_VALUES_HEADERS)
    if found:
        write_csv_records(run_dir / FOUND_VALUES_FILE, list(found), list(found[0]))
    return run_dir, consolidation(tmp_path / "batch2", NEW_LINKAGE, new)


def read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_a_reassigned_id_becomes_the_site_that_holds_its_records_now(tmp_path):
    """19000 was Lichte, and is another landfill since the rebuild: its records say it is 18988 now.
    Only the id, and the name and country that go with it, change."""
    old = {"7870": (site("7870", "Lemberg"), [(EPRTR, "L")]), "19000": (site("19000", "Lichte"), [(EPRTR, "K")])}
    new = {
        "7870": (site("7870", "Lemberg"), [(EPRTR, "L")]),
        "18988": (site("18988", "DKI Lichte"), [(EPRTR, "K")]),
        "19000": (site("19000", "Somewhere else", 41.0, 2.0, "ESP"), [(EPRTR, "Z")]),
    }
    values = [accepted("7870"), accepted("19000", "operator", "AWRM", "2026"), accepted("19000")]
    run_dir, to = make(tmp_path, old, new, values)
    before = (run_dir / ACCEPTED_VALUES_FILE).read_bytes()

    result = rekey_run(run_dir, to)

    assert {entry.old_id: (entry.new_id, entry.outcome) for entry in result.rekeyed.values()} == {
        "7870": ("7870", SAME_ID), "19000": ("18988", NEW_ID),
    }
    assert result.written == run_dir / OUT / ACCEPTED_VALUES_FILE
    assert (run_dir / ACCEPTED_VALUES_FILE).read_bytes() == before
    assert read(result.written) == [
        values[0] | {"site_name": "Lemberg"},
        values[1] | {"site_id": "18988", "site_name": "DKI Lichte"},
        values[2] | {"site_id": "18988", "site_name": "DKI Lichte"},
    ]


# --- splits --------------------------------------------------------------------------------------
def split(tmp_path, old_id, old_site, old_records, pieces):
    run_dir, to = make(tmp_path, {old_id: (old_site, old_records)}, pieces, [accepted(old_id)])
    result = rekey_run(run_dir, to)
    return result, result.rekeyed[old_id]


def test_a_split_sites_values_go_to_the_piece_that_was_searched_and_never_to_both(tmp_path):
    """The agent looked for the E-PRTR record's name at its point, so the OSM piece gets nothing, even
    where it is the piece that has the old id."""
    records = [(EPRTR, "A"), (OSM, "B")]
    result, entry = split(tmp_path, "19100", site("19100", "COVED"), records, {
        "19100": (site("19100", "Landfill", 50.003, searched=OSM), [(OSM, "B")]),
        "19050": (site("19050", "COVED"), [(EPRTR, "A")]),
    })
    assert (entry.outcome, entry.new_id, entry.decided_by) == (SPLIT, "19050", BY_SEARCHED_RECORD)
    assert [row["site_id"] for row in read(result.written)] == ["19050"]
    [row] = read(result.report)
    assert row["other_pieces"] == "19100 Landfill (osm_2022, 0.33 km)"


@pytest.mark.parametrize("old_id, first, second, chosen, decided_by", [
    # Two E-PRTR registrations of one landfill: both hold a record of the source searched.
    ("7218", ("7218", "SEMAVERT I", 50.0), ("7299", "SEMAVERT II", 50.01), "7218", BY_KEPT_ID),
    ("19419", ("19387", "Regional plant", 50.0), ("19414", "saniko", 50.01), "19414", BY_NAME),
    ("19419", ("19387", "Plant", 50.02), ("19414", "Works", 50.01), "19414", BY_DISTANCE),
])
def test_a_split_between_two_records_of_the_searched_source(tmp_path, old_id, first, second, chosen, decided_by):
    pieces = {
        site_id: (site(site_id, name, lat), [(EPRTR, record)])
        for record, (site_id, name, lat) in zip("AB", (first, second))
    }
    _result, entry = split(tmp_path, old_id, site(old_id, "Saniko"), [(EPRTR, "A"), (EPRTR, "B")], pieces)
    assert (entry.outcome, entry.new_id, entry.decided_by) == (SPLIT, chosen, decided_by)


def test_a_split_nothing_settles_stops_until_an_override_says(tmp_path):
    pieces = {
        site_id: (site(site_id, name), [(EPRTR, record)])
        for site_id, name, record in (("19387", "Plant", "A"), ("19414", "Works", "B"))
    }
    run_dir, to = make(
        tmp_path, {"19419": (site("19419", "Saniko"), [(EPRTR, "A"), (EPRTR, "B")])}, pieces, [accepted("19419")]
    )
    stale = run_dir / OUT / ACCEPTED_VALUES_FILE
    stale.parent.mkdir()
    stale.write_text("an earlier re-key's")

    rekey_run(run_dir, to, dry_run=True)
    assert stale.exists()
    result = rekey_run(run_dir, to)
    assert [(entry.old_id, entry.outcome, entry.others) for entry in result.stopped] == [("19419", UNRESOLVED, ["19387", "19414"])]
    assert result.written is None and not stale.exists()
    assert read(result.report)[0]["outcome"] == UNRESOLVED

    decided = rekey_run(run_dir, to, overrides={"19419": "19387"})
    assert decided.rekeyed["19419"].decided_by == BY_OVERRIDE
    assert [row["site_id"] for row in read(decided.written)] == ["19387"]

    with pytest.raises(RelabelError, match="aren't in"):
        rekey_run(run_dir, to, overrides={"19419": "99999"})


def test_an_id_none_of_whose_records_is_linked_now_stops(tmp_path):
    run_dir, to = make(
        tmp_path, {"19419": (site("19419", "Saniko"), [(EPRTR, "A")])}, {"5": (site("5", "Other"), [(EPRTR, "Z")])},
        [accepted("19419"), accepted("4")],
    )
    result = rekey_run(run_dir, to)
    assert [(entry.old_id, entry.outcome, entry.note) for entry in result.stopped] == [
        ("4", UNMAPPED, "not in the crosswalk the run was seeded from"),
        ("19419", UNMAPPED, "none of its records is linked now: eprtr_2022:A"),
    ]
    assert result.written is None


# --- merges --------------------------------------------------------------------------------------
def test_merged_sites_load_one_value_each_picked_as_accept_reviews_picks(tmp_path):
    """Best tier, then the newest value_date, which only found_values.csv has. opening_year is one per
    site whatever its year, so ingestion's own check on repeats wouldn't catch two."""
    old = {"18976": (site("18976", "Germendorf"), [(EPRTR, "A")]), "18980": (site("18980", "Germendorf II"), [(EPRTR, "B")])}
    new = {"18980": (site("18980", "Deponie Germendorf"), [(EPRTR, "A"), (EPRTR, "B")])}
    values = [
        accepted("18976", "opening_year", "1974", "1974", "Tier 1"), accepted("18980", "opening_year", "1975", "1975"),
        accepted("18976", "operator", "AWU", "2026", exact="FALSE"), accepted("18980", "operator", "Oberhavel Holding", "2026", exact="FALSE"),
        accepted("18976", "waste_in_place_metric_tonnes", "5", "2010"), accepted("18980", "waste_in_place_metric_tonnes", "6", "2011"),
        accepted("18980", "has_cover", "TRUE", "2019"), accepted("18976", "has_cover", "TRUE", "2019"),
    ]
    found = [
        {"review_id": f"WAIREV-{site_id}-abc", "attribute_name": "operator", "year": "2026", "value_date": date, "loaded": "yes"}
        for site_id, date in (("18976", "2020"), ("18980", "2024-05"))
    ]
    run_dir, to = make(tmp_path, old, new, values, found)

    result = rekey_run(run_dir, to)

    kept = sorted((row["attribute_name"], row["value"], row["year"]) for row in read(result.written))
    assert kept == [
        ("has_cover", "TRUE", "2019"), ("opening_year", "1974", "1974"), ("operator", "Oberhavel Holding", "2026"),
        # A yearly attribute keeps one a year.
        ("waste_in_place_metric_tonnes", "5", "2010"), ("waste_in_place_metric_tonnes", "6", "2011"),
    ]
    assert {row["site_id"] for row in read(result.written)} == {"18980"}
    report = {row["old_site_id"]: row for row in read(result.report)}
    assert (report["18976"]["merged_with"], report["18980"]["merged_with"]) == ("18980", "18976")
    assert report["18976"]["values_set_aside"] == "operator AWU (2026), kept Oberhavel Holding from 18980; " \
        "has_cover TRUE (2019), kept the same from 18980"
    assert report["18980"]["values_set_aside"] == "opening_year 1975 (1975), kept 1974 from 18976"
    assert sum(not row["_same"] for row in result.set_aside) == 2


def merged_pair(tmp_path, values, found=()):
    """7071 and 10202 become one site. Both files list 10202 last by number, first as text."""
    old = {"7071": (site("7071", "Ecija"), [(EPRTR, "A")]), "10202": (site("10202", "Ecija II"), [(EPRTR, "B")])}
    new = {"7071": (site("7071", "Ecija"), [(EPRTR, "A"), (EPRTR, "B")])}
    return make(tmp_path, old, new, values, found)


def test_a_tie_between_merged_sites_goes_by_found_values_order_and_is_marked(tmp_path):
    """accept-reviews settles a tie by found_values.csv's order, and accepted_values.csv has another:
    found_values.csv lists site 10202 before 7071. 7071's value was moved to 2024 by an SME, so no
    found row has its year."""
    values = [
        accepted("7071", "operator", "Ayuntamiento", "2024"), accepted("7071", "owner", "Diputación", "2024"),
        accepted("10202", "operator", "Mancomunidad", "2024"), accepted("10202", "owner", "Diputación", "2024"),
    ]
    found = [
        {"review_id": f"WAIREV-{site_id}-abc", "attribute_name": attribute, "year": year, "value_date": year, "loaded": "yes"}
        for site_id, year in (("10202", "2024"), ("7071", "2019")) for attribute in ("operator", "owner")
    ]
    run_dir, to = merged_pair(tmp_path, values, found)
    result = rekey_run(run_dir, to)
    assert [(row["attribute_name"], row["value"]) for row in read(result.written)] == [
        ("operator", "Mancomunidad"), ("owner", "Diputación"),
    ]
    report = {row["old_site_id"]: row["values_set_aside"] for row in read(result.report)}
    assert report == {"10202": "", "7071": (
        "operator Ayuntamiento (2024), kept Mancomunidad from 10202, tied on tier and date: check; "
        "owner Diputación (2024), kept the same from 10202"
    )}


def test_batch_1s_merged_values_go_by_year_and_a_tie_is_marked(tmp_path):
    """Batch 1 has no found_values.csv to say which of two 2024 values is newer, so the pick is marked.
    One a year newer isn't a tie."""
    run_dir, to = merged_pair(tmp_path, [
        accepted("7071", "operator", "Ayuntamiento", "2024"), accepted("7071", "owner", "Old owner", "2023"),
        accepted("10202", "operator", "Mancomunidad", "2024"), accepted("10202", "owner", "New owner", "2024"),
    ])
    result = rekey_run(run_dir, to)
    assert {row["attribute_name"]: row["value"] for row in read(result.written)} == {
        "operator": "Ayuntamiento", "owner": "New owner",
    }
    assert {row["attribute_name"]: row["_tied"] for row in result.set_aside} == {"operator": True, "owner": False}


# --- the run's files -----------------------------------------------------------------------------
def test_a_dry_run_before_review_covers_every_site_searched_and_writes_only_the_report(tmp_path):
    sites = {"7": (site("7", "A"), [(EPRTR, "A")]), "8": (site("8", "B"), [(EPRTR, "B")])}
    run_dir, to = make(tmp_path, sites, sites, found=[{"site_id": "7"}, {"site_id": "7"}, {"site_id": "8"}])
    result = rekey_run(run_dir, to, dry_run=True)
    assert sorted(result.rekeyed) == ["7", "8"]
    assert [path.name for path in (run_dir / OUT).iterdir()] == [REPORT_NAME]
    with pytest.raises(RelabelError, match="run accept-reviews first"):
        rekey_run(run_dir, to)


def test_a_run_whose_values_no_longer_load_leaves_no_earlier_copy(tmp_path):
    """accept-reviews and arbitrate empty accepted_values.csv to its header row where nothing loads. An
    earlier re-key's copy would still hand ingestion the values that were withdrawn."""
    sites = {"7": (site("7", "A"), [(EPRTR, "A")])}
    run_dir, to = make(tmp_path, sites, sites, [accepted("7")], found=[{"site_id": "7", "loaded": ""}])
    copy = rekey_run(run_dir, to).written
    assert len(read(copy)) == 1

    write_csv_records(run_dir / ACCEPTED_VALUES_FILE, [], ACCEPTED_VALUES_HEADERS)
    assert sorted(rekey_run(run_dir, to, dry_run=True).rekeyed) == ["7"]
    assert len(read(copy)) == 1
    result = rekey_run(run_dir, to)
    assert (result.written, result.values, result.rekeyed) == (copy, [], {})
    assert copy.read_text().strip().split(",") == ACCEPTED_VALUES_HEADERS

    script = Path(__file__).parents[1] / "scripts" / "rekey_accepted_values.py"
    done = subprocess.run([sys.executable, str(script), str(run_dir), "--to", str(to)], capture_output=True, text=True)
    assert done.returncode == 0 and "No values load yet" in done.stdout


def test_ids_already_in_the_new_consolidation_are_refused(tmp_path):
    """Batch 2 was seeded from the rebuild: reading its ids as old ones would move them."""
    sites = {"7": (site("7", "A"), [(EPRTR, "A")])}
    run_dir, _to = make(tmp_path, sites, sites, [accepted("7")])
    with pytest.raises(RelabelError, match="same site ids already"):
        rekey_run(run_dir, run_dir)


def test_batch_1_borrows_the_crosswalk_its_ids_are_from(tmp_path):
    """Batch 1's folder keeps the crosswalk from before wastemap_ids, so --from names a run with the one
    it was re-keyed to on 6 November. The script reports, and exits 1 where it stops."""
    old = {"19000": (site("19000", "Lichte"), [(EPRTR, "K")])}
    batch4, to = make(tmp_path, old, {"18988": (site("18988", "Lichte"), [(EPRTR, "K")])})
    batch1 = tmp_path / "batch1"
    write_csv_records(batch1 / ACCEPTED_VALUES_FILE, [accepted("19000")], ACCEPTED_VALUES_HEADERS)
    script = [sys.executable, str(Path(__file__).parents[1] / "scripts" / "rekey_accepted_values.py"), str(batch1), "--to", str(to)]

    stopped = subprocess.run(script, capture_output=True, text=True)
    assert stopped.returncode == 1 and "Not a run seeded from the database" in stopped.stdout
    done = subprocess.run([*script, "--from", str(batch4)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 site ids: 1 new id" in done.stdout
    assert [row["site_id"] for row in read(batch1 / OUT / ACCEPTED_VALUES_FILE)] == ["18988"]
