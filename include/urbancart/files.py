"""T1-T2: find the POS files of a business day and decide whether enough stores have arrived."""
from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path

# "S03.csv" -> store S03, version 1;  "s03_v2.csv" -> store S03, version 2.
# fullmatch() is used, so "S04.csv.part", "README.txt" or ".DS_Store" never match.
FILE_NAME = re.compile(r"(S\d+)(?:_v(\d+))?\.csv", re.IGNORECASE | re.ASCII)


def list_sales_files(landing_dir, business_date: dt.date) -> dict[str, Path]:
    """T1. {store_id: path} of the files that count for this business day (DATASET.md §2)."""
    folder = Path(landing_dir) / "sales" / business_date.isoformat()
    if not folder.is_dir():
        return {}

    best: dict[str, tuple[int, Path]] = {}                 # store_id -> (version, path)
    for path in sorted(folder.iterdir()):
        match = FILE_NAME.fullmatch(path.name)
        if not match or not path.is_file() or path.stat().st_size == 0:
            continue                                       # not a sales file, or a failed upload
        store_id = match.group(1).upper()
        version = int(match.group(2) or 1)                 # a number, so that v10 beats v9
        if store_id not in best or version > best[store_id][0]:
            best[store_id] = (version, path)
    return {store_id: best[store_id][1] for store_id in sorted(best)}


def expected_stores(landing_dir, business_date: dt.date) -> list[str]:
    """T2. Sorted ids of the stores that are open on this business day (landing/stores.csv)."""
    expected = []
    with open(Path(landing_dir) / "stores.csv", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            opened_on = dt.date.fromisoformat(row["opened_on"].strip())
            closed_on = (row["closed_on"] or "").strip()   # empty = still open
            if opened_on <= business_date and (
                not closed_on or business_date < dt.date.fromisoformat(closed_on)
            ):
                expected.append(row["store_id"].strip().upper())
    return sorted(expected)


def sales_ready(landing_dir, business_date: dt.date, min_share: float) -> bool:
    """T2. True when files from at least `min_share` of the expected stores have arrived."""
    expected = expected_stores(landing_dir, business_date)
    if not expected:
        return True
    found = list_sales_files(landing_dir, business_date)
    arrived = sum(1 for store_id in expected if store_id in found)
    return arrived / len(expected) >= min_share
