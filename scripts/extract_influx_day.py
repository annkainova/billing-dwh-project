#!/usr/bin/env python3
"""Перенос одного дня из InfluxDB в Postgres (схема raw).

Что делает, по шагам:
1. Забирает из InfluxDB все точки за день [00:00, 24:00) UTC:
   запросы клиентов (client_requests) и вызовы поставщиков (provider_calls).
2. Приводит старые особенности Influx к одному виду: логин лежит то в теге
   `client`, то в теге `user` — кладём в одну колонку `login`; секунды → миллисекунды.
3. Вставляет строки в raw.client_requests / raw.provider_calls.
   ON CONFLICT DO NOTHING: если день перенести ещё раз, дублей не будет.
4. Записывает, сколько точек было в Influx (raw.influx_daily_counts), и сразу
   сверяет с тем, сколько строк за день лежит в Postgres. Меньше — шаг падает.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Tuple

import psycopg2
from psycopg2.extras import execute_values


def query_influx(influx_url: str, db: str, influxql: str) -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode({"db": db, "q": influxql, "epoch": "ns"})
    url = f"{influx_url.rstrip('/')}/query?{params}"
    with urllib.request.urlopen(url, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    results = payload.get("results", [])
    if not results:
        return []
    if "error" in results[0]:
        raise RuntimeError(f"InfluxQL error: {results[0]['error']}")
    series = results[0].get("series", [])
    if not series:
        return []

    cols = series[0]["columns"]
    return [dict(zip(cols, row)) for row in series[0]["values"]]


def ns_to_utc(ns: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ns / 1_000_000_000, tz=dt.timezone.utc)


def normalize_client_request_row(row: Dict[str, Any]) -> Tuple:
    responded_ns = int(row["time"])
    requested_ns = int(row.get("requested_at_ns") or responded_ns)
    # Legacy InfluxDB quirk: login may live in `client` or `user`
    login = row.get("client") or row.get("user") or "unknown"
    timespent_ms = int(round(float(row.get("timespent") or 0.0) * 1000))
    return (
        row["request_id"],
        row.get("response_id"),
        ns_to_utc(requested_ns),
        ns_to_utc(responded_ns),
        login,
        row.get("service") or "unknown",
        row.get("request_type") or "unknown",
        row.get("request_value") or "",
        row.get("status") or "error",
        row.get("cache_kind") or "",
        timespent_ms,
        "user" if row.get("user") else "client",
    )


def normalize_provider_call_row(row: Dict[str, Any]) -> Tuple:
    called_ns = int(row["time"])
    timespent_ms = int(round(float(row.get("timespent") or 0.0) * 1000))
    return (
        row["uuid"],
        row.get("corr_id") or None,
        ns_to_utc(called_ns),
        row.get("paid_source") or "unknown",
        row.get("service") or "unknown",
        row.get("badclient") or "unknown",
        row.get("badservice") or "unknown",
        row.get("status") or "error",
        int(row.get("http_code") or 0),
        timespent_ms,
    )


def extract_day(
    *,
    target_date: dt.date,
    influx_url: str,
    influx_db: str,
    pg_conn,
) -> Dict[str, int]:
    start_iso = f"{target_date.isoformat()}T00:00:00Z"
    next_day = (target_date + dt.timedelta(days=1)).isoformat()
    end_iso = f"{next_day}T00:00:00Z"

    req_rows = query_influx(
        influx_url,
        influx_db,
        f'SELECT * FROM "client_requests" WHERE time >= \'{start_iso}\' AND time < \'{end_iso}\'',
    )
    call_rows = query_influx(
        influx_url,
        influx_db,
        f'SELECT * FROM "provider_calls" WHERE time >= \'{start_iso}\' AND time < \'{end_iso}\'',
    )

    norm_reqs = [normalize_client_request_row(r) for r in req_rows]
    norm_calls = [normalize_provider_call_row(r) for r in call_rows]

    with pg_conn.cursor() as cur:
        if norm_reqs:
            execute_values(
                cur,
                """
                INSERT INTO raw.client_requests (
                    request_id, response_id, requested_at, responded_at,
                    login, service, request_type, request_value,
                    status, cache_kind, timespent_ms, legacy_login_tag
                ) VALUES %s
                ON CONFLICT (request_id, responded_at) DO NOTHING
                """,
                norm_reqs,
                page_size=1000,
            )

        if norm_calls:
            execute_values(
                cur,
                """
                INSERT INTO raw.provider_calls (
                    call_id, request_id, called_at, provider, method,
                    login, client_service, status, http_code, timespent_ms
                ) VALUES %s
                ON CONFLICT (call_id, called_at) DO NOTHING
                """,
                norm_calls,
                page_size=1000,
            )

        # Сверка «без потерь»: сколько было в Influx и сколько теперь лежит в Postgres за этот день
        checks = (
            ("client_requests", len(req_rows), "raw.client_requests", "responded_at"),
            ("provider_calls", len(call_rows), "raw.provider_calls", "called_at"),
        )
        for measurement, influx_count, table, ts_col in checks:
            cur.execute(
                """
                INSERT INTO raw.influx_daily_counts (metric_date, measurement, influx_row_count, checked_at)
                VALUES (%s, %s, %s, NOW())
                ON CONFLICT (metric_date, measurement) DO UPDATE SET
                    influx_row_count = EXCLUDED.influx_row_count,
                    checked_at = NOW()
                """,
                (target_date, measurement, influx_count),
            )
            cur.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {ts_col} >= %s AND {ts_col} < %s",
                (start_iso, end_iso),
            )
            pg_count = cur.fetchone()[0]
            if pg_count < influx_count:
                pg_conn.rollback()
                raise RuntimeError(
                    f"Потеря данных за {target_date} ({measurement}): в Influx {influx_count}, в Postgres {pg_count}"
                )

    pg_conn.commit()
    return {"client_requests": len(norm_reqs), "provider_calls": len(norm_calls)}


def get_pg_conn():
    return psycopg2.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "15432")),
        dbname=os.environ.get("PG_DB", "billing_dwh"),
        user=os.environ.get("PG_USER", "billing"),
        password=os.environ.get("PG_PASSWORD", "billing_dev"),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract one or more UTC days from InfluxDB to Postgres raw")
    parser.add_argument("--date", help="Single UTC date YYYY-MM-DD")
    parser.add_argument("--start-date", help="Range start UTC date YYYY-MM-DD")
    parser.add_argument("--end-date", help="Range end UTC date YYYY-MM-DD (inclusive)")
    parser.add_argument("--influx-url", default=os.environ.get("INFLUX_URL", "http://localhost:18086"))
    parser.add_argument("--influx-db", default=os.environ.get("INFLUX_DB", "billing"))
    args = parser.parse_args()

    if args.date:
        start = end = dt.date.fromisoformat(args.date)
    elif args.start_date and args.end_date:
        start = dt.date.fromisoformat(args.start_date)
        end = dt.date.fromisoformat(args.end_date)
    else:
        print("ERROR: provide --date or both --start-date and --end-date", file=sys.stderr)
        return 2

    conn = get_pg_conn()
    try:
        total_reqs = 0
        total_calls = 0
        cur = start
        while cur <= end:
            counts = extract_day(
                target_date=cur,
                influx_url=args.influx_url,
                influx_db=args.influx_db,
                pg_conn=conn,
            )
            total_reqs += counts["client_requests"]
            total_calls += counts["provider_calls"]
            cur += dt.timedelta(days=1)
        print(f"Extracted {start}..{end}: {total_reqs} client_requests, {total_calls} provider_calls")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
