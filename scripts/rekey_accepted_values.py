#!/usr/bin/env python3
"""Re-key a run's accepted_values.csv to the site ids of a later consolidation run, for ingestion.

A consolidation rebuild can give a site id to another facility: dev's of 15 December 2026 reassigned
every id above 18890. Each old id's source records say which site it is now. Writes
RUN_DIR/rekeyed_<linkage>/accepted_values.csv, and rekey_report.csv with what every id became; the run's
own files aren't changed. An id whose records are linked nowhere now, or whose site was split with
nothing to say which piece was searched, stops it: only the report is written until --overrides says.

--to is any run folder seeded from the new consolidation: its seed.csv and consolidation_snapshot/ are read.

Usage:
  uv run python scripts/rekey_accepted_values.py outputs/runs/batch4 --to outputs/runs/batch2 --dry-run
  uv run python scripts/rekey_accepted_values.py outputs/runs/batch4 --to outputs/runs/batch2
  uv run python scripts/rekey_accepted_values.py ~/Downloads/batch1/wastemap_id --from outputs/runs/batch4 --to outputs/runs/batch2
Exit:   0 written (or a clean dry run), 1 stopped
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_dir", type=_path, help="The run's folder, with the accepted_values.csv accept-reviews wrote.")
    parser.add_argument("--to", type=_path, required=True, help="A run folder seeded from the consolidation to re-key to.")
    parser.add_argument(
        "--from", dest="from_dir", type=_path,
        help="A run folder seeded from the consolidation the ids are from now. Defaults to RUN_DIR; batch 1's needs one.",
    )
    parser.add_argument("--overrides", type=_path, help="A CSV of old_site_id,new_site_id, for ids that stop it.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Write only the report. Before accept-reviews has run, it covers every site in found_values.csv.",
    )
    return parser.parse_args()


def _path(text: str) -> Path:
    return Path(text).expanduser()


def main() -> int:
    from waste_ai_search.rekey import FAR_KM, SPLIT, RelabelError, read_overrides, rekey_run

    args = parse_args()
    try:
        overrides = read_overrides(args.overrides) if args.overrides else {}
        result = rekey_run(args.run_dir, args.to, args.from_dir, overrides, args.dry_run)
    except (RelabelError, FileNotFoundError) as exc:
        print(f"Stopped: {exc}")
        return 1

    entries = result.rekeyed.values()
    if not entries:
        print("No values load yet: accepted_values.csv is only its header row, so the copy is too.")
    outcomes = Counter(entry.outcome for entry in entries)
    if entries:
        print(f"{len(entries):,} site ids: " + ", ".join(f"{count:,} {outcome}" for outcome, count in outcomes.most_common()))
    decided = Counter(entry.decided_by for entry in entries if entry.outcome == SPLIT)
    if decided:
        print("Splits go to the piece that: " + ", ".join(f"{reason} ({count})" for reason, count in decided.most_common()))
    merged = [entry for entry in entries if entry.merged_with]
    if merged:
        print(f"Merged: {len(merged)} ids into {len({entry.new_id for entry in merged})} sites")
    far = [row for row in result.report_rows if row["distance_km"] and float(row["distance_km"]) > FAR_KM]
    abroad = [row for row in result.report_rows if row["new_site_id"] and row["country_iso3"] != row["new_country_iso3"]]
    for rows, what in ((far, f"more than {FAR_KM:g} km from where they were searched"), (abroad, "under another country code")):
        if rows:
            print(f"!! {len(rows)} now {what}:")
            for row in rows:
                print(
                    f"  {row['old_site_id']} {row['site_name']} ({row['country_iso3']}) -> {row['new_site_id']} "
                    f"{row['new_site_name']} ({row['new_country_iso3']}), {row['distance_km']} km"
                )
    if result.values is not None:
        print(
            f"Values: {len(result.values):,} for {len({row['site_id'] for row in result.values}):,} sites; "
            f"{len(result.set_aside)} set aside where merged sites both had one, "
            f"{sum(not row['_same'] for row in result.set_aside)} of them a different value"
        )
        tied = sum(row["_tied"] for row in result.set_aside)
        if tied:
            print(f"!! {tied} of those tied with the value kept on tier and date: check them in the report's values_set_aside")
    print(f"Report: {result.report}")
    if result.stopped:
        print(f"Stopped: nothing re-keyed until --overrides says which site these {len(result.stopped)} are:")
        for entry in result.stopped:
            print(f"  {entry.old_id}: {entry.outcome} - {entry.note}{' - ' + ', '.join(entry.others) if entry.others else ''}")
        return 1
    print(f"Wrote {result.written}" if result.written else "Dry run: only the report was written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
