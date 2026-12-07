"""Ежедневный биллинг: каждую ночь в 02:00 UTC обрабатывает вчерашний день.

Шаги по порядку:
1. generate_day       — придумать события за день и записать в InfluxDB
                        (заменяет настоящее приложение, которое пишет в Influx само)
2. extract_influx_day — перенести день из InfluxDB в Postgres (raw) и сверить счётчики
3. dbt_seed_refs      — загрузить справочники из CSV (клиенты, договоры, цены, правила)
4. dbt_run            — пересчитать события (core) и итоги (mart)
5. dbt_test           — проверки качества: если хоть одна упала, DAG красный

{{ ds }} — дата, за которую запуск (для запуска 03.12 в 02:00 это 02.12).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

DBT = "cd /opt/project/dbt_billing && dbt"

DEFAULT_ARGS = {
    "owner": "anna",
    "retries": 2,                         # упал шаг — пробуем ещё 2 раза
    "retry_delay": timedelta(minutes=2),  # с паузой 2 минуты
}

with DAG(
    dag_id="daily_billing_pipeline",
    description="Каждую ночь: события дня → Influx → Postgres → dbt → проверки",
    default_args=DEFAULT_ARGS,
    start_date=datetime(2026, 12, 1),
    schedule="0 2 * * *",
    catchup=False,
    max_active_runs=1,
    tags=["billing", "mvp"],
) as dag:
    generate_day = BashOperator(
        task_id="generate_day",
        bash_command="python3 /opt/project/scripts/generate_influx_data.py --date {{ ds }} --influx-url $INFLUX_URL",
    )

    extract_day = BashOperator(
        task_id="extract_influx_day",
        bash_command="python3 /opt/project/scripts/extract_influx_day.py --date {{ ds }}",
    )

    dbt_seed = BashOperator(task_id="dbt_seed_refs", bash_command=f"{DBT} seed --full-refresh")
    dbt_run = BashOperator(task_id="dbt_run", bash_command=f"{DBT} run")
    dbt_test = BashOperator(task_id="dbt_test", bash_command=f"{DBT} test")

    generate_day >> extract_day >> dbt_seed >> dbt_run >> dbt_test
