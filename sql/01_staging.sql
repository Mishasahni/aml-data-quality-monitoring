-- Staging: a typed view over the raw feed, then a clean transaction table for monitoring.
-- Reporting period: 2025-04-01 to 2026-03-31 (simulated data).

DROP VIEW IF EXISTS txn;
CREATE VIEW txn AS
SELECT
    t.*,
    date(t.txn_ts)                                              AS txn_date,
    substr(t.txn_ts, 1, 7)                                      AS month,
    CASE WHEN t.direction = 'CR' THEN t.amount_inr ELSE -t.amount_inr END AS signed_amount
FROM transactions_feed t;

-- Clean table: first copy of each txn_id, positive amount, inside the period,
-- known account and known channel. Monitoring rules run only on this table.
DROP TABLE IF EXISTS txn_clean;
CREATE TABLE txn_clean AS
WITH ranked AS (
    SELECT t.*, ROW_NUMBER() OVER (PARTITION BY t.txn_id ORDER BY t.txn_ts) AS rn
    FROM txn t
)
SELECT txn_id, account_id, txn_ts, txn_date, month, amount_inr, direction, channel,
       counterparty_country, signed_amount
FROM ranked
WHERE rn = 1
  AND amount_inr > 0
  AND txn_date BETWEEN '2025-04-01' AND '2026-03-31'
  AND account_id IN (SELECT account_id FROM accounts)
  AND channel IN (SELECT channel FROM ref_channels);

CREATE INDEX idx_clean_acct_ts ON txn_clean (account_id, txn_ts);
CREATE INDEX idx_clean_channel ON txn_clean (channel, direction);
