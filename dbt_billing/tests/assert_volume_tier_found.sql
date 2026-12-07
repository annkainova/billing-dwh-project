-- Падает, если у позиции с объёмной шкалой есть платные запросы, а ступень не нашлась
-- (например, дыра между ступенями в ref_price_tiers). Такой месяц посчитался бы в 0 ₽.
SELECT billing_month, legal_entity_id, item_id, requests_billable
FROM {{ ref('mart_client_month') }}
WHERE price_type = 'volume_tier'
  AND requests_billable > 0
  AND tier_price_rub IS NULL
