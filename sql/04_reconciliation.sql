-- Reconciliation: monthly movement per account in the transaction feed vs. the core-banking ledger.
-- Ledger movement = closing balance - previous closing (opening balance for April 2025).

DROP TABLE IF EXISTS recon;
CREATE TABLE recon AS
WITH led AS (
    SELECT l.account_id, substr(l.month_end, 1, 7) AS month, l.closing_balance,
           COALESCE(LAG(l.closing_balance) OVER (PARTITION BY l.account_id ORDER BY l.month_end),
                    o.opening_balance) AS prev_balance
    FROM ledger_month_end l
    JOIN opening_balances o ON o.account_id = l.account_id
),
feed AS (
    SELECT t.account_id, t.month,
           SUM(t.signed_amount)                         AS feed_movement,
           COUNT(*) - COUNT(DISTINCT t.txn_id)          AS duplicate_rows,
           SUM(t.amount_inr <= 0)                       AS invalid_amount_rows,
           SUM(a.status = 'Closed' AND t.txn_date >= a.close_date) AS after_close_rows
    FROM txn t JOIN accounts a ON a.account_id = t.account_id
    GROUP BY t.account_id, t.month
)
SELECT led.account_id, led.month,
       ROUND(led.closing_balance - led.prev_balance, 2)                              AS ledger_movement,
       ROUND(COALESCE(f.feed_movement, 0), 2)                                       AS feed_movement,
       ROUND(COALESCE(f.feed_movement, 0) - (led.closing_balance - led.prev_balance), 2) AS difference,
       CASE
           WHEN COALESCE(f.duplicate_rows, 0) > 0      THEN 'Duplicate rows in feed'
           WHEN COALESCE(f.invalid_amount_rows, 0) > 0 THEN 'Invalid amount in feed'
           WHEN COALESCE(f.after_close_rows, 0) > 0    THEN 'Posting after account closure'
           ELSE 'Transaction missing from feed'
       END AS likely_cause
FROM led LEFT JOIN feed f ON f.account_id = led.account_id AND f.month = led.month
WHERE ABS(COALESCE(f.feed_movement, 0) - (led.closing_balance - led.prev_balance)) > 0.5;
