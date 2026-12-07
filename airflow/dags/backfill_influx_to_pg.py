"""Разовый перенос истории (backfill): сентябрь–ноябрь 2026 за один запуск.

Те же шаги, что в ежедневном DAG, только сразу за диапазон дат.
Запускается вручную: кнопкой ▶ в Airflow или командой `make backfill`.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.bash import BashOperator

DBT = "cd /opt/project/dbt_billing && dbt"
RANGE = "--start-date {{ params.start_date }} --end-date {{ params.end_date }}"

with DAG(
    dag_id="backfill_influx_to_pg",
    description="Разово: история за диапазон дат → Influx → Postgres → dbt → проверки",
    default_args={"owner": "anna", "retries": 1, "retry_delay": timedelta(minutes=1)},
    start_date=datetime(2026, 9, 1),
    schedule=None,
    catchup=False,
    max_active_runs=1,
    params={
        "start_date": Param("2026-09-01", type="string", description="С какой даты (YYYY-MM-DD)"),
        "end_date": Param("2026-11-30", type="string", description="По какую дату включительно"),
    },
    tags=["billing", "mvp", "backfill"],
) as dag:
    generate_range = BashOperator(
        task_id="generate_range",
        bash_command=f"python3 /opt/project/scripts/generate_influx_data.py {RANGE} --influx-url $INFLUX_URL",
    )
    extract_range = BashOperator(
        task_id="extract_influx_range",
        bash_command=f"python3 /opt/project/scripts/extract_influx_day.py {RANGE}",
    )
    dbt_seed = BashOperator(task_id="dbt_seed_refs", bash_command=f"{DBT} seed --full-refresh")
    dbt_run = BashOperator(task_id="dbt_run", bash_command=f"{DBT} run")
    dbt_test = BashOperator(task_id="dbt_test", bash_command=f"{DBT} test")

    generate_range >> extract_range >> dbt_seed >> dbt_run >> dbt_test
