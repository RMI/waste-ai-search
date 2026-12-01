#!/usr/bin/env python3
"""Write batch 1's accepted_values.csv from its re-keyed resolved.csv and reviewed workbook.

A one-off (build step 5 of docs/plans/2026-10-21-approve-sources-site-by-site.md): batch 1 ran before
accept-reviews, so this writes the file accept-reviews would have, and ingestion loads batch 1 like any
later run. Only the values that load are written; see src/waste_ai_search/batch1_accepted.py for which.
Run it on the copies relabel_to_wastemap_id.py wrote, never on the originals, whose IDs no longer name a
facility.

Usage:
  uv run python scripts/convert_batch1_to_accepted_values.py RELABELLED_DIR
  uv run python scripts/convert_batch1_to_accepted_values.py RELABELLED_DIR --out-dir ~/Downloads/batch1/accepted
Exit:   0 written, 1 stopped (nothing written)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "relabelled_dir",
        help="The folder relabel_to_wastemap_id.py wrote, holding resolved.csv and batch1_review.xlsx. Read only.",
    )
    parser.add_argument("--out-dir", help="Where accepted_values.csv goes. Defaults to RELABELLED_DIR.")
    return parser.parse_args()


def main() -> int:
    from waste_ai_search.batch1_accepted import RUN_ID, ConversionError, convert_batch1, summary
    from waste_ai_search.relabel import RESOLVED_NAME

    args = parse_args()
    source = Path(args.relabelled_dir).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else source
    try:
        conversion = convert_batch1(source / RESOLVED_NAME, source / f"{RUN_ID}_review.xlsx", out_dir)
    except (ConversionError, FileNotFoundError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {out_dir / 'accepted_values.csv'}: {summary(conversion)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
