-- Шаг 8. Сумма за месяц: одна строка = клиент × месяц × позиция договора.
-- Это «счёт», разложенный по строкам (ТР-30 в упрощённом виде).
--
--   за запрос:      платные запросы × цена на момент каждого запроса
--   фикс за месяц:  цена позиции, действующая на 1-е число месяца
--   объёмная шкала: ВСЕ платные запросы месяца × цена ступени, в которую попало их число
--                   (ступени — ref_price_tiers; пока месяц не закрыт, сумма предварительная)
--   НДС:            сверху, только если у юрлица vat_mode = 'vat' (ТР-11, ТР-18)

WITH months AS (
    SELECT DISTINCT billing_month FROM {{ ref('ev_client_requests') }}
),

usage AS (
    SELECT
        billing_month,
        item_id,
        COUNT(*)                                 AS requests_total,
        COUNT(*) FILTER (WHERE is_billable)      AS requests_billable,
        COALESCE(SUM(amount_kop) FILTER (WHERE is_billable), 0) AS usage_kop
    FROM {{ ref('ev_client_requests') }}
    WHERE item_id IS NOT NULL
    GROUP BY 1, 2
),

fixed AS (
    SELECT
        m.billing_month,
        i.item_id,
        p.price_kop AS fixed_kop
    FROM months m
    JOIN {{ ref('ref_contract_items') }} i
        ON i.price_type = 'fixed_month'
    JOIN {{ ref('ref_contracts') }} c
        ON c.contract_id = i.contract_id
       AND m.billing_month >= c.valid_from
       AND (c.valid_to IS NULL OR m.billing_month < c.valid_to)
    JOIN {{ ref('ref_prices') }} p
        ON p.item_id = i.item_id
       AND m.billing_month >= (p.valid_from AT TIME ZONE 'UTC')::date
       AND (p.valid_to IS NULL OR m.billing_month < (p.valid_to AT TIME ZONE 'UTC')::date)
),

-- Объёмная шкала: сколько платных запросов за месяц → какая ступень → цена для всех.
tier AS (
    SELECT
        u.billing_month,
        u.item_id,
        t.price_kop AS tier_kop
    FROM usage u
    JOIN {{ ref('ref_contract_items') }} i
        ON i.item_id = u.item_id
       AND i.price_type = 'volume_tier'
    JOIN {{ ref('ref_prices') }} p
        ON p.item_id = i.item_id
       AND u.billing_month >= (p.valid_from AT TIME ZONE 'UTC')::date
       AND (p.valid_to IS NULL OR u.billing_month < (p.valid_to AT TIME ZONE 'UTC')::date)
    JOIN {{ ref('ref_price_tiers') }} t
        ON t.price_id = p.price_id
       AND u.requests_billable >= t.qty_from
       AND (t.qty_to IS NULL OR u.requests_billable <= t.qty_to)
),

lines AS (
    SELECT
        COALESCE(u.billing_month, f.billing_month) AS billing_month,
        COALESCE(u.item_id, f.item_id)             AS item_id,
        COALESCE(u.requests_total, 0)              AS requests_total,
        COALESCE(u.requests_billable, 0)           AS requests_billable,
        t.tier_kop,
        COALESCE(u.usage_kop, 0) + COALESCE(f.fixed_kop, 0)
            + COALESCE(u.requests_billable * t.tier_kop, 0) AS net_kop
    FROM usage u
    FULL OUTER JOIN fixed f
        ON f.billing_month = u.billing_month
       AND f.item_id = u.item_id
    LEFT JOIN tier t
        ON t.billing_month = u.billing_month
       AND t.item_id = u.item_id
)

SELECT
    l.billing_month,
    c.legal_entity_id,
    le.legal_entity_name,
    le.vat_mode,
    c.contract_no,
    i.item_id,
    i.product_code,
    p.product_name,
    i.price_type,
    l.requests_total,
    l.requests_billable,
    ROUND(l.tier_kop / 100.0, 2) AS tier_price_rub,   -- цена ступени (только для объёмной шкалы)
    l.billing_month < DATE_TRUNC('month', CURRENT_DATE)::date AS is_month_closed,
    ROUND(l.net_kop / 100.0, 2) AS amount_net_rub,
    ROUND(
        CASE WHEN le.vat_mode = 'vat' THEN l.net_kop * {{ var('vat_rate') }} ELSE 0 END / 100.0, 2
    ) AS vat_rub,
    ROUND(
        CASE WHEN le.vat_mode = 'vat' THEN l.net_kop * (1 + {{ var('vat_rate') }}) ELSE l.net_kop END / 100.0, 2
    ) AS amount_total_rub
FROM lines l
JOIN {{ ref('ref_contract_items') }} i ON i.item_id = l.item_id
JOIN {{ ref('ref_contracts') }} c      ON c.contract_id = i.contract_id
JOIN {{ ref('ref_legal_entities') }} le ON le.legal_entity_id = c.legal_entity_id
JOIN {{ ref('ref_products') }} p       ON p.product_code = i.product_code
ORDER BY 1, 2, i.item_id
