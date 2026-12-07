-- Падает, если запрос платный, а продукта, позиции договора или цены нет.
-- Такой запрос не попал бы в счёт — деньги потеряны.
-- На защите: make demo-bad-batch подкладывает 5 запросов к новой ручке без продукта.
SELECT
    request_id,
    responded_at,
    login,
    service,
    product_code,
    item_id,
    price_id
FROM {{ ref('ev_client_requests') }}
WHERE is_billable
  AND (product_code IS NULL OR item_id IS NULL OR price_id IS NULL)
