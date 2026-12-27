"""
UrbanCart daily sales pipeline (Week 3).

Every day at 06:00 Tashkent time, load yesterday's POS files into the warehouse, check the data
quality, publish the mart and write the daily report. Requirements: TASKS.md, T8-T10.

Tasks:   [wait_for_sales, create_tables] >> load_sales >> check_quality >> build_daily_summary >> write_report

The scheduler re-parses this file every 30 seconds, so the top level only DEFINES the DAG. Variables,
files, the database and the `urbancart` package are touched inside the task functions.
"""
from __future__ import annotations

import datetime as dt

import pendulum
from airflow.exceptions import AirflowFailException
from airflow.providers.standard.sensors.python import PythonSensor
from airflow.sdk import DAG, Variable, task

TIMEZONE = "Asia/Tashkent"


# ---------------------------------------------------------------- helpers (called inside tasks only)
def business_date_for(logical_date: dt.datetime) -> dt.date:
    """The run at 06:00 on 6 December loads business day 5 December.

    Airflow gives the logical date in UTC, so convert it to Tashkent time before taking the date.
    """
    return pendulum.instance(logical_date).in_timezone(TIMEZONE).date() - dt.timedelta(days=1)


def landing_dir() -> str:
    return Variable.get("urbancart_landing_dir", default="/opt/airflow/data/landing")


def warehouse_connection():
    """A new connection to the warehouse. Use it as `with closing(warehouse_connection()) as conn:`"""
    from airflow.providers.postgres.hooks.postgres import PostgresHook

    return PostgresHook(postgres_conn_id="urbancart_dw").get_conn()


def enough_sales_files(logical_date: dt.datetime, **_) -> bool:
    """The question the sensor asks every 10 minutes. Airflow passes `logical_date` by name."""
    from urbancart import files

    min_share = float(Variable.get("urbancart_min_store_share", default="0.8"))
    return files.sales_ready(landing_dir(), business_date_for(logical_date), min_share)


# ---------------------------------------------------------------- the DAG
with DAG(
    dag_id="urbancart_daily",
    description="Load yesterday's POS sales, check the quality, publish the mart and the report",
    schedule="0 6 * * *",                                  # in the time zone of start_date: Tashkent
    start_date=pendulum.datetime(2026, 12, 2, tz=TIMEZONE),
    end_date=pendulum.datetime(2026, 12, 15, 6, tz=TIMEZONE),
    catchup=True,
    max_active_runs=1,
    default_args={
        "owner": "data-team",
        "retries": 2,
        "retry_delay": dt.timedelta(minutes=5),
    },
    tags=["urbancart"],
    doc_md=__doc__,
) as dag:

    # mode="reschedule": between two checks the task gives its worker slot back.
    wait_for_sales = PythonSensor(
        task_id="wait_for_sales",
        python_callable=enough_sales_files,
        mode="reschedule",
        poke_interval=10 * 60,
        timeout=3 * 60 * 60,
    )

    @task(task_id="create_tables")
    def create_tables_task() -> None:
        from contextlib import closing

        from urbancart import warehouse

        with closing(warehouse_connection()) as conn:
            warehouse.create_tables(conn)

    @task(task_id="load_sales")
    def load_sales_task(logical_date: dt.datetime) -> dict:
        from contextlib import closing

        from urbancart import files, transform, warehouse

        business_date = business_date_for(logical_date)
        landing = landing_dir()
        expected = files.expected_stores(landing, business_date)
        catalog = transform.load_catalog(landing)
        batches = {
            store_id: transform.read_sales_file(path, business_date, catalog)
            for store_id, path in files.list_sales_files(landing, business_date).items()
            if store_id in expected                        # others are reported under ignored_files
        }
        with closing(warehouse_connection()) as conn:
            warehouse.load_sales(conn, business_date, batches)
        # The return value goes to XCom (the metadata database): a small summary, never the rows.
        return {
            "business_date": business_date.isoformat(),
            "stores": len(batches),
            "rows_loaded": sum(len(batch.rows) for batch in batches.values()),
        }

    @task(task_id="check_quality")
    def check_quality_task(logical_date: dt.datetime) -> None:
        from contextlib import closing

        from urbancart import warehouse

        business_date = business_date_for(logical_date)
        max_reject_rate = float(Variable.get("urbancart_max_reject_rate", default="0.05"))
        with closing(warehouse_connection()) as conn:
            problems = warehouse.check_quality(conn, business_date, max_reject_rate)
        if problems:
            # Bad data stays bad, so this exception fails the task at once, without retries.
            # The next tasks don't run: the mart and the report of this day aren't published.
            raise AirflowFailException(f"Quality gate failed for {business_date}: {', '.join(problems)}")

    @task(task_id="build_daily_summary")
    def build_daily_summary_task(logical_date: dt.datetime) -> None:
        from contextlib import closing

        from urbancart import warehouse

        with closing(warehouse_connection()) as conn:
            warehouse.build_daily_summary(conn, business_date_for(logical_date))

    @task(task_id="write_report")
    def write_report_task(logical_date: dt.datetime) -> str:
        import json
        from contextlib import closing
        from pathlib import Path

        from urbancart import files, report

        business_date = business_date_for(logical_date)
        landing = landing_dir()
        expected = files.expected_stores(landing, business_date)
        found = files.list_sales_files(landing, business_date)
        with closing(warehouse_connection()) as conn:
            content = report.build_report(conn, business_date, expected, found)

        reports_dir = Path(Variable.get("urbancart_reports_dir", default="/opt/airflow/reports"))
        reports_dir.mkdir(parents=True, exist_ok=True)
        path = reports_dir / f"{business_date.isoformat()}.json"
        path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(path)

    (
        [wait_for_sales, create_tables_task()]
        >> load_sales_task()
        >> check_quality_task()
        >> build_daily_summary_task()
        >> write_report_task()
    )
