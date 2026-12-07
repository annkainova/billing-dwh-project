-- Шаг 9. Сверка с ручным Excel: критерий готовности MVP из требований —
-- «сумма из биллинга за месяц совпадает с Excel по всем клиентам, а каждое расхождение объяснено».
-- Excel выдуманный: seeds/excel/excel_manual_totals.csv. Сравниваем сумму без НДС.

WITH billing AS (
    SELECT billing_month, legal_entity_id, legal_entity_name, SUM(amount_net_rub) AS billing_rub
    FROM {{ ref('mart_client_month') }}
    GROUP BY 1, 2, 3
)

SELECT
    x.billing_month,
    x.legal_entity_id,
    b.legal_entity_name,
    b.billing_rub,
    x.amount_net_rub AS excel_rub,
    ROUND(COALESCE(b.billing_rub, 0) - x.amount_net_rub, 2) AS diff_rub,
    CASE
        WHEN ABS(COALESCE(b.billing_rub, 0) - x.amount_net_rub) < 0.01 THEN 'совпало'
        ELSE 'расхождение'
    END AS check_status,
    x.comment AS excel_comment
FROM {{ ref('excel_manual_totals') }} x
LEFT JOIN billing b
    ON b.billing_month = x.billing_month
   AND b.legal_entity_id = x.legal_entity_id
ORDER BY 1, 2
