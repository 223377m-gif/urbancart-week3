"""T4: read one POS file into valid rows and rejects."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import parsing


@dataclass
class Batch:
    """The result of reading one POS file (given: don't change it)."""
    file_name: str
    rows: list[dict] = field(default_factory=list)       # valid, de-duplicated lines
    rejects: list[tuple[int, str]] = field(default_factory=list)   # (line_number, reason)
    rows_read: int = 0
    duplicates: int = 0


def load_catalog(landing_dir) -> dict[str, str]:
    """sku -> unit ('pcs' or 'kg'). Given."""
    with open(Path(landing_dir) / "catalog" / "products.csv", newline="", encoding="utf-8") as f:
        return {r["sku"].strip().upper(): r["unit"].strip() for r in csv.DictReader(f)}


CENT = Decimal("0.01")


class RowRejected(Exception):
    """A data row breaks a rule; str(exc) is the reject reason, e.g. "BAD_QTY"."""


def _check(reason: str, parse, *args):
    """parse(*args), but a value it can't accept becomes a reject with this reason."""
    try:
        return parse(*args)
    except (ValueError, OverflowError) as exc:             # OverflowError: a date in year 1 or 9999
        raise RowRejected(reason) from exc


def _parse_row(row: dict, business_date: dt.date, catalog: dict[str, str]) -> dict:
    """One valid sales line. The checks run in the order of DATASET.md, so the first reason wins."""
    sold_at = _check("BAD_TIMESTAMP", parsing.parse_sold_at, row["sold_at"])
    if _check("BAD_TIMESTAMP", parsing.business_date_of, sold_at) != business_date:
        raise RowRejected("WRONG_DATE")

    sku = "".join(row["sku"].split()).upper()              # split() cuts at any white space
    if sku not in catalog:
        raise RowRejected("UNKNOWN_SKU")

    qty = _check("BAD_QTY", parsing.parse_qty, row["qty"], catalog[sku])
    unit_price = _check("BAD_PRICE", parsing.parse_price, row["unit_price"])
    discount = _check("BAD_DISCOUNT", parsing.parse_discount, row["discount"])

    return {
        "receipt_id": row["receipt_id"],
        "line_no": int(row["line_no"]),
        "sold_at": sold_at,
        "sku": sku,
        "qty": qty,
        "unit_price": unit_price,
        "discount": discount,
        "amount": (qty * unit_price * (1 - discount)).quantize(CENT, ROUND_HALF_UP),
        "payment": row["payment"].upper(),
    }


def read_sales_file(path, business_date: dt.date, catalog: dict[str, str]) -> Batch:
    """T4. Read one POS file: valid de-duplicated rows, rejects with line numbers (DATASET.md §2)."""
    path = Path(path)
    batch = Batch(file_name=path.name)
    seen: set[tuple[str, int]] = set()                     # (receipt_id, line_no) already kept

    with open(path, newline="", encoding="utf-8-sig") as f:
        delimiter = ";" if ";" in f.readline() else ","
        f.seek(0)
        # DictReader reads by column NAME, so the column order and extra columns don't matter.
        # restval="": the missing columns of a cut-off row become empty text instead of None.
        reader = csv.DictReader(f, delimiter=delimiter, restval="")
        for row in reader:
            batch.rows_read += 1
            try:
                line = _parse_row(row, business_date, catalog)
            except RowRejected as rejected:
                batch.rejects.append((reader.line_num, str(rejected)))
                continue
            # Only valid rows get here, so a rejected line never hides a later valid one.
            key = (line["receipt_id"], line["line_no"])
            if key in seen:
                batch.duplicates += 1
                continue
            seen.add(key)
            batch.rows.append(line)
    return batch
