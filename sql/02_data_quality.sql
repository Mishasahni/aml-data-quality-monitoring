-- Data-quality scorecard: one row per check with the population tested and the rows that failed.
-- As-of date for KYC checks: 2026-03-31. KYC update cycle: High risk 2 years, Medium 8, Low 10.

DROP TABLE IF EXISTS dq_results;
CREATE TABLE dq_results AS
SELECT 'DQ01' AS check_id, 'Completeness' AS dimension, 'customers' AS table_name,
       'Customer risk rating is missing' AS description,
       (SELECT COUNT(*) FROM customers) AS population,
       (SELECT COUNT(*) FROM customers WHERE risk_rating IS NULL) AS failed
UNION ALL
SELECT 'DQ02', 'Completeness', 'customers', 'KYC last-reviewed date is missing',
       (SELECT COUNT(*) FROM customers),
       (SELECT COUNT(*) FROM customers WHERE kyc_last_reviewed IS NULL)
UNION ALL
SELECT 'DQ03', 'Completeness', 'customers', 'PAN not on file',
       (SELECT COUNT(*) FROM customers),
       (SELECT COUNT(*) FROM customers WHERE pan_on_file = 0)
UNION ALL
SELECT 'DQ04', 'Validity', 'transactions_feed', 'Amount is zero or negative',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn WHERE amount_inr <= 0)
UNION ALL
SELECT 'DQ05', 'Validity', 'transactions_feed', 'Transaction date outside the reporting period',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn WHERE txn_date NOT BETWEEN '2025-04-01' AND '2026-03-31')
UNION ALL
SELECT 'DQ06', 'Validity', 'transactions_feed', 'Channel not in reference list',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn WHERE channel NOT IN (SELECT channel FROM ref_channels))
UNION ALL
SELECT 'DQ07', 'Validity', 'transactions_feed', 'Counterparty country code not in reference list',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn WHERE counterparty_country NOT IN (SELECT country_code FROM ref_countries))
UNION ALL
SELECT 'DQ08', 'Uniqueness', 'transactions_feed', 'Duplicate transaction rows (same txn_id)',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) - COUNT(DISTINCT txn_id) FROM txn)
UNION ALL
SELECT 'DQ09', 'Referential integrity', 'transactions_feed', 'Transaction account not found in accounts',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn WHERE account_id NOT IN (SELECT account_id FROM accounts))
UNION ALL
SELECT 'DQ10', 'Referential integrity', 'accounts', 'Account customer not found in customers',
       (SELECT COUNT(*) FROM accounts),
       (SELECT COUNT(*) FROM accounts WHERE customer_id NOT IN (SELECT customer_id FROM customers))
UNION ALL
SELECT 'DQ11', 'Consistency', 'transactions_feed', 'Transaction posted on or after account closure',
       (SELECT COUNT(*) FROM txn),
       (SELECT COUNT(*) FROM txn t JOIN accounts a ON a.account_id = t.account_id
         WHERE a.status = 'Closed' AND t.txn_date >= a.close_date)
UNION ALL
SELECT 'DQ12', 'Consistency', 'customers', 'PEP customer not rated High risk',
       (SELECT COUNT(*) FROM customers WHERE pep_flag = 1),
       (SELECT COUNT(*) FROM customers WHERE pep_flag = 1 AND risk_rating <> 'High')
UNION ALL
SELECT 'DQ13', 'Timeliness', 'customers', 'KYC review overdue for the customer risk rating',
       (SELECT COUNT(*) FROM customers WHERE kyc_last_reviewed IS NOT NULL AND risk_rating IS NOT NULL),
       (SELECT COUNT(*) FROM customers
         WHERE kyc_last_reviewed IS NOT NULL AND risk_rating IS NOT NULL
           AND date(kyc_last_reviewed, CASE risk_rating WHEN 'High' THEN '+2 years'
                                                        WHEN 'Medium' THEN '+8 years'
                                                        ELSE '+10 years' END) < '2026-03-31')
UNION ALL
SELECT 'DQ14', 'Compliance', 'transactions_feed', 'Cash deposit above Rs 50,000 by a customer without PAN',
       (SELECT COUNT(*) FROM txn_clean WHERE channel = 'CASH' AND direction = 'CR' AND amount_inr > 50000),
       (SELECT COUNT(*) FROM txn_clean t
          JOIN accounts a ON a.account_id = t.account_id
          JOIN customers c ON c.customer_id = a.customer_id
         WHERE t.channel = 'CASH' AND t.direction = 'CR' AND t.amount_inr > 50000 AND c.pan_on_file = 0);
