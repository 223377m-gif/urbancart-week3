"""
My own tests: the edge cases of DATASET.md on small hand-made files.

    PYTHONPATH=include pytest -q                  # Windows (PowerShell): $env:PYTHONPATH="include"; pytest -q

The database tests run when URBANCART_TEST_DSN is set. They WIPE the `urbancart` schema of that
database, so point it at a separate one (e.g. dbname=urbancart_test), not at the real warehouse.
"""
import datetime as dt
import os
from decimal import Decimal

import pytest

from urbancart import files, parsing, report, transform, warehouse

DAY = dt.date(2026, 12, 5)
CATALOG = {"SKU-1": "pcs", "SKU-2": "kg"}
HEADER = "receipt_id,line_no,sold_at,sku,qty,unit_price,discount,payment"


# ---------------------------------------------------------------- T1-T2
@pytest.fixture
def landing(tmp_path):
    (tmp_path / "stores.csv").write_text(
        "store_id,name,city,opened_on,closed_on\n"
        "S02,B,Tashkent,2025-01-01,\n"
        "S01,A,Tashkent,2026-12-05,\n"                     # opens today: expected
        "S03,C,Tashkent,2025-01-01,2026-12-05\n"           # closed_on is the first closed day
        "S04,D,Tashkent,2026-12-06,\n", encoding="utf-8")  # opens tomorrow
    (tmp_path / "sales" / "2026-12-05").mkdir(parents=True)
    return tmp_path


def upload(landing, *names, text="x"):
    for name in names:
        (landing / "sales" / "2026-12-05" / name).write_text(text, encoding="utf-8")


def names(landing):
    return {store: path.name for store, path in files.list_sales_files(landing, DAY).items()}


def test_highest_version_is_compared_as_a_number(landing):
    upload(landing, "S01.csv", "S01_v2.csv", "S01_v9.csv", "S01_v10.csv")
    assert names(landing) == {"S01": "S01_v10.csv"}


def test_other_files_are_ignored_and_ids_are_upper_case(landing):
    upload(landing, "s02_V3.CSV", "S01.csv.part", ".DS_Store", "README.txt", "S05.csv.bak", "S06_final.csv")
    assert names(landing) == {"S02": "s02_V3.CSV"}


def test_empty_file_does_not_count_even_as_the_highest_version(landing):
    upload(landing, "S01.csv")
    upload(landing, "S01_v2.csv", "S02.csv", text="")
    assert names(landing) == {"S01": "S01.csv"}


def test_missing_day_folder(landing):
    assert files.list_sales_files(landing, dt.date(2030, 1, 1)) == {}


def test_expected_stores_boundaries(landing):
    assert files.expected_stores(landing, DAY) == ["S01", "S02"]


def test_sales_ready_counts_only_expected_stores(landing):
    upload(landing, "S01.csv", "S03.csv", "S99.csv")       # S03 is closed, S99 is unknown
    assert files.sales_ready(landing, DAY, 0.5) is True    # exactly the minimum is enough
    assert files.sales_ready(landing, DAY, 0.51) is False
    assert files.sales_ready(landing, dt.date(2020, 1, 1), 1.0) is True    # no store expected


# ---------------------------------------------------------------- T3
@pytest.mark.parametrize("text", [
    "", "yesterday", "2026-12-05", "2026-12-05 14:40", "2026-13-05 10:00:00", "2026-12-05 25:00:00",
    "5.12.2026 10:00:00", "12/05/2026 10:00:00", " 2026-12-05 10:00:00", "2026-12-05 10:00:00\n",
])
def test_bad_timestamps(text):
    with pytest.raises(ValueError):
        parsing.parse_sold_at(text)


def test_any_offset_is_converted_to_tashkent():
    want = dt.datetime(2026, 12, 6, 1, 30, tzinfo=parsing.TZ)
    for text in ("2026-12-05T20:30:00Z", "2026-12-06T01:30:00+05:00", "2026-12-05T17:00:00-03:30"):
        got = parsing.parse_sold_at(text)
        assert got == want and got.utcoffset() == dt.timedelta(hours=5)
        assert parsing.business_date_of(got) == DAY


def test_business_date_of_a_utc_datetime():
    assert parsing.business_date_of(dt.datetime(2026, 12, 5, 22, 59, 59, tzinfo=dt.timezone.utc)) == DAY
    assert parsing.business_date_of(dt.datetime(2026, 12, 5, 23, 0, tzinfo=dt.timezone.utc)) == dt.date(2026, 12, 6)


@pytest.mark.parametrize("text", [
    "", "-", "abc", " 5", "5 ", "1 000", "1,000.5", "1.2.3", ".5", "5.", "+5", "--5", "1e3", "NaN", "5\n", "٥",
])
def test_not_a_number(text):
    with pytest.raises(ValueError):
        parsing.parse_decimal(text)


def test_qty():
    assert parsing.parse_qty("-2", "pcs") == -2
    assert parsing.parse_qty("2.0", "pcs") == 2
    assert parsing.parse_qty("-0,848", "kg") == Decimal("-0.848")
    for text, unit in [("0", "pcs"), ("0,000", "kg"), ("-0", "pcs"), ("-1.5", "pcs")]:
        with pytest.raises(ValueError):
            parsing.parse_qty(text, unit)


def test_discount():
    for text in ("0.15", "0,15", "15%"):
        assert parsing.parse_discount(text) == Decimal("0.15")
    assert parsing.parse_discount("12,5%") == Decimal("0.125")
    assert parsing.parse_discount("0") == 0
    for text in ("1", "1.5", "100%", "120%", "-0.1", "-5%", "%", "abc"):
        with pytest.raises(ValueError):
            parsing.parse_discount(text)


# ---------------------------------------------------------------- T4
def read(tmp_path, *lines, header=HEADER, name="S01.csv"):
    path = tmp_path / name
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    return transform.read_sales_file(path, DAY, CATALOG)


def test_first_failing_rule_gives_the_reason(tmp_path):
    batch = read(
        tmp_path,
        "R1,1,,NOPE,0,0,2,cash",                           # line 2: everything is wrong
        "R1,2,2026-12-05 03:59:59,NOPE,0,0,2,cash",        # line 3: still business day 4 December
        "R1,3,2026-12-05 04:00:00,NOPE,0,0,2,cash",
        "R1,4,2026-12-05 04:00:00,SKU-1,1.5,0,2,cash",
        "R1,5,2026-12-05 04:00:00,SKU-1,1,0,2,cash",
        "R1,6,2026-12-05 04:00:00,SKU-1,1,10,2,cash",
        "R1,7,2026-12-06 03:59:59, sku - 1 ,1,10,,cash",   # valid: after midnight, untidy sku
    )
    assert batch.rejects == [(2, "BAD_TIMESTAMP"), (3, "WRONG_DATE"), (4, "UNKNOWN_SKU"),
                             (5, "BAD_QTY"), (6, "BAD_PRICE"), (7, "BAD_DISCOUNT")]
    assert batch.rows == [{
        "receipt_id": "R1", "line_no": 7, "sold_at": dt.datetime(2026, 12, 6, 3, 59, 59, tzinfo=parsing.TZ),
        "sku": "SKU-1", "qty": Decimal(1), "unit_price": Decimal(10), "discount": Decimal(0),
        "amount": Decimal("10.00"), "payment": "CASH",
    }]
    assert batch.rows_read == 7


def test_duplicates_are_counted_among_valid_rows_only(tmp_path):
    batch = read(
        tmp_path,
        "R1,1,2026-12-05 10:00:00,SKU-1,abc,10,,CASH",     # rejected: must not hide the next line
        "R1,1,2026-12-05 10:00:00,SKU-1,1,10,,CASH",       # the first valid one is kept
        "R1,1,2026-12-05 10:00:00,SKU-1,2,10,,CASH",       # duplicate
        "R1,1,2026-12-05 10:00:00,SKU-1,abc,10,,CASH",     # a reject, not a duplicate
    )
    assert [r["qty"] for r in batch.rows] == [1]
    assert (batch.rows_read, batch.duplicates) == (4, 1)
    assert batch.rejects == [(2, "BAD_QTY"), (5, "BAD_QTY")]


def test_eu_file_with_other_column_order(tmp_path):
    batch = read(tmp_path, "05.12.2026 10:00:00;C01;R1;1;SKU-2;0,333;100,5;0,15;Card",
                 header="sold_at;cashier_id;receipt_id;line_no;sku;qty;unit_price;discount;payment")
    assert batch.rejects == []
    assert batch.rows[0]["amount"] == Decimal("28.45")     # 0.333 * 100.5 * 0.85 = 28.446525


def test_amount_is_rounded_half_up_also_for_refunds(tmp_path):
    batch = read(tmp_path, "R1,1,2026-12-05 10:00:00,SKU-2,0.5,0.01,,CASH",
                 "R1R,1,2026-12-05 10:00:00,SKU-2,-0.5,0.01,,CASH")
    assert [r["amount"] for r in batch.rows] == [Decimal("0.01"), Decimal("-0.01")]


def test_header_only_file(tmp_path):
    batch = read(tmp_path, name="S11.csv")
    assert (batch.file_name, batch.rows_read, batch.rows, batch.rejects) == ("S11.csv", 0, [], [])


# ---------------------------------------------------------------- T5-T7 (need a database)
DSN = os.environ.get("URBANCART_TEST_DSN")
needs_db = pytest.mark.skipif(not DSN, reason="set URBANCART_TEST_DSN to run the database tests")
TABLES = {
    "sales_lines": "business_date, store_id, receipt_id, line_no, sold_at, sku, qty, unit_price, discount, amount, payment",
    "rejects": "business_date, store_id, file_name, line_number, reason",
    "load_audit": "business_date, store_id, file_name, rows_read, rows_loaded, rows_rejected, duplicates",
    "daily_store_sales": "business_date, store_id, receipts, items, gross_amount, refunds_amount, net_amount",
}


@pytest.fixture(params=["psycopg2", "psycopg"])            # Airflow's PostgresHook returns psycopg 3
def conn(request):
    conn = pytest.importorskip(request.param).connect(DSN)
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS urbancart CASCADE")
    conn.commit()
    warehouse.create_tables(conn)
    yield conn
    conn.close()


def snapshot(conn):
    """Everything in the warehouse, except loaded_at."""
    content = {}
    with conn.cursor() as cur:
        for table, columns in TABLES.items():
            cur.execute(f"SELECT {columns} FROM urbancart.{table}")
            content[table] = sorted(cur.fetchall())
    conn.rollback()
    return content


def make_batch(store, *lines, rejects=(), duplicates=0, name=None):
    """lines: (receipt_id, line_no, qty, amount)"""
    rows = [{"receipt_id": f"{store}-{r}", "line_no": n, "sold_at": dt.datetime(2026, 12, 5, 12, tzinfo=parsing.TZ),
             "sku": "SKU-1", "qty": Decimal(q), "unit_price": Decimal(10), "discount": Decimal(0),
             "amount": Decimal(a), "payment": "CASH"} for r, n, q, a in lines]
    return transform.Batch(name or f"{store}.csv", rows, list(rejects),
                           len(rows) + len(rejects) + duplicates, duplicates)


def run_day(conn, day, batches):
    warehouse.load_sales(conn, day, batches)
    warehouse.build_daily_summary(conn, day)


@needs_db
def test_rerun_leaves_exactly_what_one_run_leaves(conn):
    other_day = dt.date(2026, 12, 4)
    run_day(conn, other_day, {"S01": make_batch("S01", ("old", 1, 1, 10))})
    new = {"S01": make_batch("S01", ("a", 1, 1, 10), name="S01_v2.csv"), "S03": make_batch("S03")}
    run_day(conn, DAY, new)
    once = snapshot(conn)

    # Another run in between, with a store and rejects that the last run doesn't have.
    run_day(conn, DAY, {"S01": make_batch("S01", ("a", 1, 5, 50), ("b", 1, 1, 10), rejects=[(9, "BAD_QTY")]),
                        "S02": make_batch("S02", ("c", 1, 1, 10))})
    assert snapshot(conn) != once
    run_day(conn, DAY, new)
    assert snapshot(conn) == once
    run_day(conn, DAY, new)
    assert snapshot(conn) == once


@needs_db
def test_a_crash_halfway_keeps_the_previous_state(conn):
    run_day(conn, DAY, {"S01": make_batch("S01", ("a", 1, 1, 10))})
    before = snapshot(conn)
    broken = make_batch("S02", ("b", 1, 1, 10), rejects=[(3, None)])       # reason is NOT NULL
    with pytest.raises(Exception, match="null value"):
        warehouse.load_sales(conn, DAY, {"S02": broken})
    assert snapshot(conn) == before                                        # and conn is still usable


@needs_db
def test_mart_with_refunds_and_an_empty_store(conn):
    run_day(conn, DAY, {
        "S01": make_batch("S01", ("a", 1, 2, 20), ("a", 2, 1, 10), ("b", 1, 1, "5.50"), ("aR", 1, -1, -10)),
        "S02": make_batch("S02"),
        "S03": make_batch("S03", ("xR", 1, -1, -7)),
    })
    assert snapshot(conn)["daily_store_sales"] == [
        (DAY, "S01", 2, 4, Decimal("35.50"), 10, Decimal("25.50")),
        (DAY, "S02", 0, 0, 0, 0, 0),
        (DAY, "S03", 0, 0, 0, 7, -7),
    ]


@needs_db
def test_check_quality(conn):
    assert warehouse.check_quality(conn, DAY, 0.05) == ["NO_DATA"]
    line = [("a", n, 1, 10) for n in range(1, 20)]
    warehouse.load_sales(conn, DAY, {
        "S03": make_batch("S03", *line[:9], rejects=[(2, "BAD_QTY")]),     # 10%
        "S02": make_batch("S02", *line, rejects=[(2, "BAD_QTY")]),         # exactly 5%: fine
        "S01": make_batch("S01", rejects=[(2, "BAD_QTY")]),                # 100%
        "S04": make_batch("S04"),                                          # no rows: fine
    })
    assert warehouse.check_quality(conn, DAY, 0.05) == ["HIGH_REJECTS:S01", "HIGH_REJECTS:S03"]
    assert warehouse.check_quality(conn, DAY, 1.0) == []


@needs_db
def test_report(conn, landing):
    upload(landing, "S01_v2.csv", "S99.csv", "S03.csv")
    run_day(conn, DAY, {"S01": make_batch("S01", ("a", 1, 1, "10.50"), duplicates=2,
                                          rejects=[(3, "WRONG_DATE"), (4, "BAD_QTY"), (5, "BAD_QTY")])})
    got = report.build_report(conn, DAY, files.expected_stores(landing, DAY), files.list_sales_files(landing, DAY))
    assert got == {
        "business_date": "2026-12-05", "expected_stores": ["S01", "S02"], "loaded_stores": ["S01"],
        "missing_stores": ["S02"], "ignored_files": ["S03.csv", "S99.csv"], "rows_loaded": 1,
        "rows_rejected": 3, "duplicates": 2, "rejects_by_reason": {"BAD_QTY": 2, "WRONG_DATE": 1},
        "net_amount": "10.50",
    }
    assert list(got["rejects_by_reason"]) == ["BAD_QTY", "WRONG_DATE"]


@needs_db
def test_report_of_an_empty_day(conn):
    assert report.build_report(conn, DAY, [], {})["net_amount"] == "0.00"
