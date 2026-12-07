-- Запрос клиента с «паспортом» для счёта: чей логин, какой продукт, платный ли,
-- по какому правилу и по какой цене. Одна строка = один запрос (ТР-01, ТР-04).
--
-- Шаги внутри запроса (они же шаги 3–7 в объяснении):
--   3. логин → юрлицо                 (ref_accounts, ref_legal_entities)
--   4. ручка → код продукта            (ref_service_products)
--   5. платный или нет + номер правила (ref_billable_rules)
--   6. договор → позиция → цена на момент ответа (ref_contracts, ref_contract_items, ref_prices)
--   7. месяц счёта = месяц ответа      (ТР-05)

WITH req AS (
    SELECT
        request_id,
        response_id,
        requested_at,
        responded_at,
        LOWER(TRIM(login)) AS login,
        TRIM(service) AS service,
        LOWER(TRIM(status)) AS status,
        COALESCE(NULLIF(TRIM(cache_kind), ''), 'none') AS cache_kind,
        timespent_ms,
        legacy_login_tag
    FROM {{ source('raw', 'client_requests') }}
)

SELECT
    req.request_id,
    req.response_id,
    req.requested_at,
    req.responded_at,
    -- шаг 7: месяц счёта по времени ОТВЕТА, не запроса (ТР-05)
    DATE_TRUNC('month', req.responded_at AT TIME ZONE 'UTC')::date AS billing_month,

    -- шаг 3: чей запрос
    req.login,
    acc.legal_entity_id,

    -- шаг 4: какой продукт
    req.service,
    sp.product_code,

    req.status,
    req.cache_kind,

    -- шаг 5: платный ли и почему (ТР-21, ТР-22)
    COALESCE(rule.is_billable, FALSE) AS is_billable,
    rule.rule_id,

    -- шаг 6: позиция договора и цена на момент ответа (ТР-14, ТР-16, ТР-19)
    item.item_id,
    item.price_type,
    price.price_id,
    CASE
        WHEN NOT COALESCE(rule.is_billable, FALSE) THEN 0
        WHEN item.price_type = 'fixed_month' THEN 0   -- за фикс платят раз в месяц, не за запрос
        WHEN item.price_type = 'volume_tier' THEN NULL -- цена по шкале известна только по итогу месяца (mart_client_month)
        ELSE price.price_kop
    END AS amount_kop,

    req.timespent_ms,
    req.legacy_login_tag
FROM req
LEFT JOIN {{ ref('ref_accounts') }} acc
    ON acc.login = req.login
LEFT JOIN {{ ref('ref_service_products') }} sp
    ON sp.service = req.service

-- Правило платности: из подходящих берём одно, с самым высоким приоритетом.
-- '*' в правиле значит «любое значение».
LEFT JOIN LATERAL (
    SELECT r.rule_id, r.is_billable
    FROM {{ ref('ref_billable_rules') }} r
    WHERE (r.legal_entity_id = '*' OR r.legal_entity_id = acc.legal_entity_id)
      AND (r.status = '*' OR r.status = req.status)
      AND (r.cache_kind = '*' OR r.cache_kind = req.cache_kind)
    ORDER BY r.priority DESC
    LIMIT 1
) rule ON TRUE

-- Позиция договора: договор этого юрлица, действующий в день ответа, с этим продуктом.
LEFT JOIN LATERAL (
    SELECT i.item_id, i.price_type
    FROM {{ ref('ref_contracts') }} c
    JOIN {{ ref('ref_contract_items') }} i
        ON i.contract_id = c.contract_id
    WHERE c.legal_entity_id = acc.legal_entity_id
      AND i.product_code = sp.product_code
      AND (req.responded_at AT TIME ZONE 'UTC')::date >= c.valid_from
      AND (c.valid_to IS NULL OR (req.responded_at AT TIME ZONE 'UTC')::date < c.valid_to)
    LIMIT 1
) item ON TRUE

-- Цена позиции, которая действовала в момент ответа (SCD2: valid_from ≤ ответ < valid_to).
LEFT JOIN {{ ref('ref_prices') }} price
    ON price.item_id = item.item_id
   AND req.responded_at >= price.valid_from
   AND (price.valid_to IS NULL OR req.responded_at < price.valid_to)
