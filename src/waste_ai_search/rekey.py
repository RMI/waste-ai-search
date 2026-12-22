"""Re-key a run's accepted_values.csv to the site ids of a later consolidation run.

A run's site_ids are the wastemap_ids of the consolidation it was seeded from. Dev's rebuild of 15
December 2026 (precise_v1, linkage 84b354aa) reassigned every id above 18890, so batches 1, 4 and 5,
whose ids are 23 October's (linkage 7a52ddae), name the wrong sites until re-keyed: 486 of batch 4's
636 ids and 516 of batch 5's 993 change.

The bridge is the source records, as for batch 1's first re-key (relabel.py): the old crosswalk
gives the (data_source, facility_id) records behind each old id, and the new one gives the site each
record belongs to now.

- One site: the old id becomes it.
- Several: the site was split. Its values go to one piece, never to two, which would count one
  landfill twice: the piece whose record gave the name and point the agent searched for (split_piece).
- One that another old id also becomes: the two sites were merged. Where both have a value for one
  attribute and year, one is picked as accept-reviews picks between sources (found_values.pick_values).
- None, or a split nothing settles: stops the re-key, until an override says which site it is.

accepted_values.csv is the only file ingestion loads, so it is the only one re-keyed, and into a new
folder. The run's own files and the SMEs' workbook keep the ids they were searched under, which the
workbook's decisions and review_id are read back by.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .accept_reviews import ACCEPTED, ACCEPTED_VALUES_FILE, LOADED, load_order
from .arbitration import date_key, decision_key, same_value
from .credibility import attribute_sources
from .found_values import FOUND_VALUES_FILE, pick_values
from .input_loader import SEED_NAME, load_sites, write_csv_records
from .lists import id_order
from .locate import haversine_km, seed_point
from .relabel import Record, RelabelError, read_crosswalk_csv
from .schema import ACCEPTED_VALUES_HEADERS, normalize_scalar
from .snapshot import CROSSWALK_TABLE, MANIFEST_NAME, snapshot_dir


REPORT_NAME = "rekey_report.csv"
REPORT_HEADERS = [
    "old_site_id", "new_site_id", "outcome", "decided_by", "site_name", "new_site_name", "country_iso3",
    "new_country_iso3", "distance_km", "values", "merged_with", "other_pieces", "values_set_aside", "note",
]

SAME_ID = "same id"
NEW_ID = "new id"
SPLIT = "split"
UNRESOLVED = "split, unresolved"
UNMAPPED = "unmapped"
STOPPING_OUTCOMES = (UNRESOLVED, UNMAPPED)

# What settled which site an old id becomes, where its records didn't agree on one.
BY_SEARCHED_RECORD = "holds the record that gave the name and point searched"
BY_KEPT_ID = "kept the old id"
BY_NAME = "has the same name"
BY_DISTANCE = "is the nearest"
BY_OVERRIDE = "override"

# The seed attributes that say which site the agent was sent to look for.
SEARCHED_ATTRIBUTES = ("found_facility_name", "found_latitude", "found_longitude")
# How much nearer one piece must be than the next to be the nearest: a pair of registrations of one
# landfill can be metres apart.
NEAREST_BY_KM = 0.05
# A re-keyed site further than this from where it was searched is worth a look.
FAR_KM = 1.0


@dataclass(frozen=True)
class Consolidation:
    """A consolidation run as a run folder seeded from it saved it."""

    run_id: str
    linkage_run_id: str
    sites: dict[str, dict[str, Any]]
    records: dict[str, set[Record]]
    site_ids: dict[Record, set[str]]


@dataclass
class Rekeyed:
    """What one of the run's site ids becomes."""

    old_id: str
    outcome: str
    new_id: str = ""
    decided_by: str = ""
    # The other sites its records belong to now.
    others: list[str] = field(default_factory=list)
    merged_with: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class RekeyResult:
    rekeyed: dict[str, Rekeyed]
    # Each old id's report row, as written.
    report_rows: list[dict[str, Any]]
    # None where the run has no accepted_values.csv yet, or the re-key stopped.
    values: list[dict[str, Any]] | None
    set_aside: list[dict[str, Any]]
    report: Path
    written: Path | None = None

    @property
    def stopped(self) -> list[Rekeyed]:
        return [entry for entry in self.rekeyed.values() if entry.outcome in STOPPING_OUTCOMES]


def read_consolidation(folder: Path) -> Consolidation:
    """The consolidation a run folder was seeded from: its seed.csv and consolidation_snapshot/."""
    snapshot = snapshot_dir(folder)
    seed, manifest = Path(folder) / SEED_NAME, snapshot / MANIFEST_NAME
    crosswalk_path = snapshot / f"{CROSSWALK_TABLE}.csv.gz"
    missing = [str(path) for path in (seed, manifest, crosswalk_path) if not path.is_file()]
    if missing:
        raise RelabelError(f"Not a run seeded from the database, as it has no {', '.join(missing)}.")
    run = json.loads(manifest.read_text(encoding="utf-8"))["consolidation_run"]
    crosswalk = read_crosswalk_csv(crosswalk_path)
    records: dict[str, set[Record]] = defaultdict(set)
    for record, site_ids in crosswalk.wastemap_ids.items():
        for site_id in site_ids:
            records[site_id].add(record)
    sites = {normalize_scalar(site.get("site_id")): site for site in load_sites(seed)[0]}
    return Consolidation(run["run_id"], run["entity_linkage_run_id"], sites, dict(records), crosswalk.wastemap_ids)


def read_overrides(path: Path) -> dict[str, str]:
    """The sites a person has decided: a CSV of old_site_id and new_site_id."""
    rows = _read_csv(path)
    if rows and not {"old_site_id", "new_site_id"} <= rows[0].keys():
        raise RelabelError(f"{path} needs old_site_id and new_site_id columns; it has {list(rows[0])}.")
    return {normalize_scalar(row["old_site_id"]): normalize_scalar(row["new_site_id"]) for row in rows}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


# --- which site each id becomes ------------------------------------------------------------------
def rekey_ids(
    old_ids: Iterable[str], old: Consolidation, new: Consolidation, overrides: dict[str, str] | None = None
) -> dict[str, Rekeyed]:
    """What each of the run's site ids becomes."""
    overrides = overrides or {}
    rekeyed = {old_id: _rekey_id(old_id, old, new, overrides.get(old_id, "")) for old_id in sorted(set(old_ids), key=id_order)}
    sharing: dict[str, list[str]] = defaultdict(list)
    for entry in rekeyed.values():
        if entry.new_id:
            sharing[entry.new_id].append(entry.old_id)
    for entry in rekeyed.values():
        entry.merged_with = [old_id for old_id in sharing.get(entry.new_id, ()) if old_id != entry.old_id]
    return rekeyed


def _rekey_id(old_id: str, old: Consolidation, new: Consolidation, override: str) -> Rekeyed:
    pieces: dict[str, set[Record]] = defaultdict(set)
    records = old.records.get(old_id, set())
    for record in records:
        for site_id in new.site_ids.get(record, ()):
            pieces[site_id].add(record)

    if override:
        chosen, decided_by = override, BY_OVERRIDE
    elif not pieces:
        listed = ", ".join(":".join(record) for record in sorted(records))
        note = f"none of its records is linked now: {listed}" if records else "not in the crosswalk the run was seeded from"
        return Rekeyed(old_id, UNMAPPED, note=note)
    elif len(pieces) == 1:
        chosen, decided_by = next(iter(pieces)), ""
    else:
        chosen, decided_by = split_piece(old_id, pieces, old.sites.get(old_id, {}), new.sites)
    others = sorted((site_id for site_id in pieces if site_id != chosen), key=id_order)
    if not chosen:
        return Rekeyed(old_id, UNRESOLVED, others=others, note="nothing says which piece was searched")
    if chosen not in new.sites:
        return Rekeyed(old_id, UNMAPPED, others=others, note=f"site {chosen} is not in the new seed")
    outcome = SPLIT if others else SAME_ID if chosen == old_id else NEW_ID
    return Rekeyed(old_id, outcome, chosen, decided_by, others)


def split_piece(
    old_id: str, pieces: dict[str, set[Record]], searched: dict[str, Any], sites: dict[str, dict[str, Any]]
) -> tuple[str, str]:
    """Which piece of a split site its values go to, and what settled it, or two blanks where nothing
    does. The agent was sent to look for a name at a point, and SMEs confirmed pages about it, so it is
    the piece holding the record that gave them. Where more than one does, such as two E-PRTR
    registrations of one landfill: the one that kept the id, or has the same name, or is nearest."""
    sources = attribute_sources(searched.get("attribute_sources"))
    named_by = {sources[attribute] for attribute in SEARCHED_ATTRIBUTES if attribute in sources}
    holders = [
        site_id for site_id, records in pieces.items() if any(data_source in named_by for data_source, _id in records)
    ]
    if len(holders) == 1:
        return holders[0], BY_SEARCHED_RECORD
    left = holders or list(pieces)
    if old_id in left:
        return old_id, BY_KEPT_ID
    name = normalize_scalar(searched.get("site_name")).casefold()
    named = [site_id for site_id in left if name and normalize_scalar(sites.get(site_id, {}).get("site_name")).casefold() == name]
    if len(named) == 1:
        return named[0], BY_NAME
    distances = {site_id: distance_km(searched, sites.get(site_id, {})) for site_id in left}
    if None not in distances.values():
        nearest, next_nearest = sorted(left, key=distances.get)[:2]
        if distances[next_nearest] - distances[nearest] > NEAREST_BY_KM:
            return nearest, BY_DISTANCE
    return "", ""


def distance_km(one: dict[str, Any], other: dict[str, Any]) -> float | None:
    ours, theirs = seed_point(one), seed_point(other)
    return haversine_km(*ours, *theirs) if ours and theirs else None


# --- the values ----------------------------------------------------------------------------------
def rekey_values(
    values: list[dict[str, Any]],
    rekeyed: dict[str, Rekeyed],
    sites: dict[str, dict[str, Any]],
    found: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """accepted_values.csv's rows at their new sites, and the ones set aside at merged sites, where
    the sites' values are for one attribute and year. Each set aside carries what was kept (`_kept`),
    whether it gives the same value (`_same`), and whether nothing says which of two different values
    is better (`_tied`): one tier and one date. A row changes only in its site_id, and the name and
    country that go with it.

    `found` is the run's found_values.csv, for what accept-reviews picks by that accepted_values.csv
    doesn't hold: the full date, and its order, which settles a tie. Batch 1 has none, so its values
    go by year, and a tie by its own order."""
    dates: dict[tuple[Any, ...], Any] = {}
    order: dict[tuple[Any, ...], int] = {}
    for index, row in enumerate(found):
        if row.get("loaded") == LOADED:
            field_of_pair = row.get("review_id"), row.get("attribute_name")
            dates[(*field_of_pair, row.get("year"))] = row.get("value_date")
            order.setdefault((*field_of_pair, row.get("year")), index)
            # For a value an SME moved to another year, which no row here has.
            order.setdefault(field_of_pair, index)
    moved = []
    for row in values:
        entry = rekeyed[row["site_id"]]
        site = sites[entry.new_id]
        # accepted_values.csv has no value_date, which picking between two values goes by.
        dated = dates.get((row["review_id"], row["attribute_name"], row["year"]))
        moved.append({
            **row,
            "site_id": entry.new_id,
            "site_name": normalize_scalar(site.get("site_name")),
            "country_iso3": normalize_scalar(site.get("country_iso3")),
            "status": ACCEPTED,
            "source_id": row["source_url"],
            "value_date": dated or (row["year"] if row.get("is_year_exact") == "TRUE" else ""),
            "_old_id": row["site_id"],
        })
    merging = [row for row in moved if rekeyed[row["_old_id"]].merged_with]
    merging.sort(key=lambda row: order.get(
        (row["review_id"], row["attribute_name"], row["year"]),
        order.get((row["review_id"], row["attribute_name"]), len(found)),
    ))
    picked = pick_values(merging, statuses=(ACCEPTED,))
    chosen = {id(row) for row in picked.values()}
    kept = [row for row in moved if id(row) in chosen or not rekeyed[row["_old_id"]].merged_with]
    set_aside = []
    for row in moved:
        if rekeyed[row["_old_id"]].merged_with and id(row) not in chosen:
            winner = picked[decision_key(row["site_id"], row["attribute_name"], int(row["year"]))]
            same = same_value(row["value"], winner["value"], row["attribute_name"])
            tied = not same and row["source_tier"] == winner["source_tier"] and (
                date_key(row["value_date"]) == date_key(winner["value_date"])
            )
            set_aside.append({**row, "_kept": winner, "_same": same, "_tied": tied})
    # Ingestion's require_one_value_per_record refuses the whole file for one repeat.
    fields = Counter((row["site_id"], row["attribute_name"], row["year"]) for row in kept)
    repeated = [" ".join(key) for key, count in fields.items() if count > 1]
    if repeated:
        raise RelabelError(f"Two values for one site, attribute and year, which ingestion refuses: {'; '.join(repeated[:5])}")
    kept.sort(key=load_order)
    return kept, set_aside


# --- a run ---------------------------------------------------------------------------------------
def rekey_run(
    run_dir: Path,
    to_dir: Path,
    from_dir: Path | None = None,
    overrides: dict[str, str] | None = None,
    dry_run: bool = False,
) -> RekeyResult:
    """Re-key a run's accepted_values.csv to the consolidation `to_dir` was seeded from, into the run's
    rekeyed_<linkage> folder, and report what every site id becomes. `from_dir` is a run seeded from
    the consolidation the file's ids are from, where the run's own folder doesn't hold it (batch 1's).

    A dry run writes only the report, and where the run has no accepted values yet, covers every site
    in its found_values.csv. A re-key that stops writes only the report too. The copy an earlier re-key
    wrote is removed first, as it would look current beside either. An accepted_values.csv that is only
    its header row, which accept-reviews and arbitrate write where nothing loads, gives a copy that is too.
    """
    run_dir = Path(run_dir)
    old, new = read_consolidation(from_dir or run_dir), read_consolidation(to_dir)
    if old.linkage_run_id == new.linkage_run_id:
        raise RelabelError(f"{from_dir or run_dir} and {to_dir} have the same site ids already (linkage {new.linkage_run_id}).")
    accepted_path, found_path = run_dir / ACCEPTED_VALUES_FILE, run_dir / FOUND_VALUES_FILE
    values = _read_csv(accepted_path) if accepted_path.is_file() else []
    found = _read_csv(found_path) if found_path.is_file() else []
    if not accepted_path.is_file() and not (dry_run and found):
        raise RelabelError(f"No {accepted_path}: run accept-reviews first.")
    unknown = {site_id: new_id for site_id, new_id in (overrides or {}).items() if new_id not in new.sites}
    if unknown:
        raise RelabelError(f"Overrides name sites that aren't in {to_dir}'s seed: {unknown}")

    out_dir = run_dir / f"rekeyed_{new.linkage_run_id[:8]}"
    copy = out_dir / ACCEPTED_VALUES_FILE
    if not dry_run:
        copy.unlink(missing_ok=True)
    covered = values or (found if dry_run else [])
    rekeyed = rekey_ids((row["site_id"] for row in covered), old, new, overrides)
    result = RekeyResult(rekeyed, [], None, [], out_dir / REPORT_NAME)
    if accepted_path.is_file() and (values or not dry_run) and not result.stopped:
        result.values, result.set_aside = rekey_values(values, rekeyed, new.sites, found)
    result.report_rows = _report_rows(result, Counter(row["site_id"] for row in values), old, new)
    write_csv_records(result.report, result.report_rows, REPORT_HEADERS)
    if result.values is not None and not dry_run:
        write_csv_records(copy, result.values, ACCEPTED_VALUES_HEADERS)
        result.written = copy
    return result


def _report_rows(result: RekeyResult, counts: Counter, old: Consolidation, new: Consolidation) -> list[dict[str, Any]]:
    """A row per old id: those that stop the re-key first, then splits, merges and the rest."""
    set_aside: dict[str, list[str]] = defaultdict(list)
    for row in result.set_aside:
        kept = row["_kept"]
        against = "the same" if row["_same"] else kept["value"]
        set_aside[row["_old_id"]].append(
            f"{row['attribute_name']} {row['value']} ({row['year']}), kept {against} from {kept['_old_id']}"
            + (", tied on tier and date: check" if row["_tied"] else "")
        )
    rows = []
    for entry in result.rekeyed.values():
        was, now = old.sites.get(entry.old_id, {}), new.sites.get(entry.new_id, {})
        km = distance_km(was, now)
        rows.append({
            "old_site_id": entry.old_id,
            "new_site_id": entry.new_id,
            "outcome": entry.outcome,
            "decided_by": entry.decided_by,
            "site_name": was.get("site_name", ""),
            "new_site_name": now.get("site_name", ""),
            "country_iso3": was.get("country_iso3", ""),
            "new_country_iso3": now.get("country_iso3", ""),
            "distance_km": "" if km is None else f"{km:.2f}",
            "values": counts.get(entry.old_id, ""),
            "merged_with": "; ".join(entry.merged_with),
            "other_pieces": "; ".join(_piece_text(site_id, was, new) for site_id in entry.others),
            "values_set_aside": "; ".join(set_aside[entry.old_id]),
            "note": entry.note,
        })
    order = {UNMAPPED: 0, UNRESOLVED: 0, SPLIT: 1}
    return sorted(rows, key=lambda row: (
        order.get(row["outcome"], 2 if row["merged_with"] else 3), id_order(row["old_site_id"])
    ))


def _piece_text(site_id: str, was: dict[str, Any], new: Consolidation) -> str:
    """Another piece of a split site, with enough to check by eye that it is right to leave it out."""
    site = new.sites.get(site_id, {})
    km = distance_km(was, site)
    sources = ", ".join(sorted({data_source for data_source, _id in new.records.get(site_id, ())}))
    away = "" if km is None else f", {km:.2f} km"
    return f"{site_id} {normalize_scalar(site.get('site_name'))} ({sources}{away})"
