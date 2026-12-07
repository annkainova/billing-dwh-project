-- TR-05: Billing month MUST match the UTC month of `responded_at` (not `requested_at`).
SELECT
    request_id,
    requested_at,
    responded_at,
    billing_month
FROM {{ ref('ev_client_requests') }}
WHERE billing_month <> DATE_TRUNC('month', responded_at AT TIME ZONE 'UTC')::date
