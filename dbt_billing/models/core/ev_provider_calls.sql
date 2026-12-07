-- Вызов поставщика (ТР-02). В MVP только записываем и привязываем к клиенту и запросу.
-- Деньги поставщикам (себестоимость) — после MVP.
SELECT
    c.call_id,
    c.request_id,
    c.called_at,
    DATE_TRUNC('month', c.called_at AT TIME ZONE 'UTC')::date AS billing_month,
    LOWER(TRIM(c.provider)) AS provider_code,
    c.method,
    LOWER(TRIM(c.login)) AS login,
    acc.legal_entity_id,
    c.client_service AS service,
    LOWER(TRIM(c.status)) AS status,
    c.http_code,
    c.timespent_ms
FROM {{ source('raw', 'provider_calls') }} c
LEFT JOIN {{ ref('ref_accounts') }} acc
    ON acc.login = LOWER(TRIM(c.login))
