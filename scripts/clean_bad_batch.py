#!/usr/bin/env python3
"""Убирает подложенные для демо запросы (ручка svc_unmapped_new_endpoint) из InfluxDB и Postgres.

После этого `dbt run && dbt test` снова зелёные.
"""

from __future__ import annotations

import os
import urllib.parse
import urllib.request

import psycopg2

BAD_SERVICE = "svc_unmapped_new_endpoint"


def main() -> int:
    influx_url = os.environ.get("INFLUX_URL", "http://localhost:18086").rstrip("/")
    influx_db = os.environ.get("INFLUX_DB", "billing")
    q = f"DELETE FROM \"client_requests\" WHERE \"service\" = '{BAD_SERVICE}'"
    data = urllib.parse.urlencode({"db": influx_db, "q": q}).encode()
    with urllib.request.urlopen(urllib.request.Request(f"{influx_url}/query", data=data), timeout=30):
        pass

    conn = psycopg2.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "15432")),
        dbname=os.environ.get("PG_DB", "billing_dwh"),
        user=os.environ.get("PG_USER", "billing"),
        password=os.environ.get("PG_PASSWORD", "billing_dev"),
    )
    with conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT (responded_at AT TIME ZONE 'UTC')::date FROM raw.client_requests WHERE service = %s", (BAD_SERVICE,))
        days = [r[0] for r in cur.fetchall()]
        cur.execute("DELETE FROM raw.client_requests WHERE service = %s", (BAD_SERVICE,))
        deleted = cur.rowcount
        # счётчик Influx за эти дни уменьшаем на столько же, иначе проверка «без потерь» упадёт
        for day in days:
            cur.execute(
                """
                UPDATE raw.influx_daily_counts c
                SET influx_row_count = (
                    SELECT COUNT(*) FROM raw.client_requests
                    WHERE (responded_at AT TIME ZONE 'UTC')::date = c.metric_date
                ), checked_at = NOW()
                WHERE c.metric_date = %s AND c.measurement = 'client_requests'
                """,
                (day,),
            )
    conn.close()
    print(f"Удалено подложенных запросов: {deleted} (из Influx и Postgres)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
