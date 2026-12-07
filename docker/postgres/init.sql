-- Отдельные базы для служебных нужд Airflow и Metabase (один Postgres на всех — меньше памяти на маке)
CREATE DATABASE airflow;
CREATE DATABASE metabase;

\connect billing_dwh;

-- Три «этажа» хранилища:
--   raw  — события как пришли из InfluxDB (сюда пишет Airflow)
--   core — 11 таблиц MVP: 9 справочников + 2 таблицы событий (их строит dbt)
--   mart — итоги: сумма за месяц по клиенту и сверка с Excel (их строит dbt)
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS mart;

-- Запросы клиентов из InfluxDB (measurement client_requests).
-- НФ-02: таблица разбита на части по месяцу ответа (responded_at).
CREATE TABLE IF NOT EXISTS raw.client_requests (
    request_id      UUID         NOT NULL,
    response_id     UUID         NULL,
    requested_at    TIMESTAMPTZ  NOT NULL,
    responded_at    TIMESTAMPTZ  NOT NULL,
    login           TEXT         NOT NULL,
    service         TEXT         NOT NULL,
    request_type    TEXT         NOT NULL,
    request_value   TEXT         NOT NULL,
    status          TEXT         NOT NULL,
    cache_kind      TEXT         NOT NULL DEFAULT '',
    timespent_ms    INTEGER      NOT NULL,
    legacy_login_tag TEXT        NOT NULL,   -- в каком теге Influx лежал логин: client или user
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (request_id, responded_at)
) PARTITION BY RANGE (responded_at);

-- Вызовы поставщиков из InfluxDB (measurement provider_calls)
CREATE TABLE IF NOT EXISTS raw.provider_calls (
    call_id         UUID         NOT NULL,
    request_id      UUID         NULL,      -- связь с запросом клиента (corr_id)
    called_at       TIMESTAMPTZ  NOT NULL,
    provider        TEXT         NOT NULL,
    method          TEXT         NOT NULL,
    login           TEXT         NOT NULL,
    client_service  TEXT         NOT NULL,
    status          TEXT         NOT NULL,
    http_code       INTEGER      NOT NULL,
    timespent_ms    INTEGER      NOT NULL,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (call_id, called_at)
) PARTITION BY RANGE (called_at);

-- Части по месяцам: сентябрь 2026 — март 2027, остальное падает в default
DO $$
DECLARE
    m DATE := DATE '2026-09-01';
BEGIN
    WHILE m < DATE '2027-04-01' LOOP
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS raw.client_requests_%s PARTITION OF raw.client_requests FOR VALUES FROM (%L) TO (%L)',
            to_char(m, 'YYYY_MM'), m::timestamptz, (m + INTERVAL '1 month')::timestamptz);
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS raw.provider_calls_%s PARTITION OF raw.provider_calls FOR VALUES FROM (%L) TO (%L)',
            to_char(m, 'YYYY_MM'), m::timestamptz, (m + INTERVAL '1 month')::timestamptz);
        m := m + INTERVAL '1 month';
    END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS raw.client_requests_default PARTITION OF raw.client_requests DEFAULT;
CREATE TABLE IF NOT EXISTS raw.provider_calls_default PARTITION OF raw.provider_calls DEFAULT;

CREATE INDEX IF NOT EXISTS idx_raw_requests_login ON raw.client_requests (login, responded_at);
CREATE INDEX IF NOT EXISTS idx_raw_calls_request ON raw.provider_calls (request_id);

-- Сколько точек было в InfluxDB за день. Нужна для проверки «перенесли без потерь» (ТР-03).
CREATE TABLE IF NOT EXISTS raw.influx_daily_counts (
    metric_date       DATE         NOT NULL,
    measurement       TEXT         NOT NULL,   -- client_requests или provider_calls
    influx_row_count  BIGINT       NOT NULL,
    checked_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (metric_date, measurement)
);
