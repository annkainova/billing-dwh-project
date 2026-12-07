-- Проверка «перенесли без потерь» (ТР-03): падает, если за какой-то день
-- в Postgres (core) строк меньше, чем было точек в InfluxDB.
WITH pg AS (
    SELECT 'client_requests' AS measurement, (responded_at AT TIME ZONE 'UTC')::date AS metric_date, COUNT(*) AS pg_count
    FROM {{ ref('ev_client_requests') }}
    GROUP BY 1, 2
    UNION ALL
    SELECT 'provider_calls', (called_at AT TIME ZONE 'UTC')::date, COUNT(*)
    FROM {{ ref('ev_provider_calls') }}
    GROUP BY 1, 2
)
SELECT
    c.metric_date,
    c.measurement,
    c.influx_row_count,
    COALESCE(pg.pg_count, 0) AS pg_count
FROM {{ source('raw', 'influx_daily_counts') }} c
LEFT JOIN pg
    ON pg.metric_date = c.metric_date
   AND pg.measurement = c.measurement
WHERE COALESCE(pg.pg_count, 0) < c.influx_row_count
