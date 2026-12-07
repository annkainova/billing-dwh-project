FROM apache/airflow:2.10.4-python3.11

USER airflow

RUN pip install --no-cache-dir \
    dbt-core==1.8.8 \
    dbt-postgres==1.8.2 \
    psycopg2-binary==2.9.9 \
    requests==2.32.3
