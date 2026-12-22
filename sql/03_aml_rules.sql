-- Transaction-monitoring rules (illustrative thresholds, simulated data). One alert per account per rule.

DROP TABLE IF EXISTS alerts_raw;
CREATE TABLE alerts_raw (
    rule_id TEXT, account_id TEXT, first_seen TEXT, txn_count INTEGER, total_amount REAL, detail TEXT
);

-- R1 Structuring: 4+ cash deposits of Rs 40,000-49,999 within 7 days
-- (just under the Rs 50,000 level where PAN is required for cash deposits).
INSERT INTO alerts_raw
WITH band AS (
    SELECT account_id, txn_date, amount_inr FROM txn_clean
    WHERE channel = 'CASH' AND direction = 'CR' AND amount_inr >= 40000 AND amount_inr < 50000
),
win AS (
    SELECT b.account_id, b.txn_date,
           (SELECT COUNT(*) FROM band x WHERE x.account_id = b.account_id
              AND x.txn_date BETWEEN date(b.txn_date, '-6 days') AND b.txn_date) AS n7,
           (SELECT SUM(x.amount_inr) FROM band x WHERE x.account_id = b.account_id
              AND x.txn_date BETWEEN date(b.txn_date, '-6 days') AND b.txn_date) AS amt7
    FROM band b
)
SELECT 'R1_STRUCTURING', account_id, MIN(txn_date), MAX(n7), ROUND(MAX(amt7), 2),
       'Up to ' || MAX(n7) || ' cash deposits of Rs 40k-50k within 7 days'
FROM win WHERE n7 >= 4
GROUP BY account_id;

-- R2 Pass-through: a credit of Rs 2 lakh+ where 80%+ leaves the account within 48 hours, 2+ times in the year.
INSERT INTO alerts_raw
WITH big AS (
    SELECT account_id, txn_id, txn_ts, amount_inr FROM txn_clean
    WHERE direction = 'CR' AND amount_inr >= 200000 AND channel IN ('NEFT', 'RTGS', 'IMPS')
),
ev AS (
    SELECT b.account_id, b.txn_ts, b.amount_inr,
           (SELECT COALESCE(SUM(d.amount_inr), 0) FROM txn_clean d
             WHERE d.account_id = b.account_id AND d.direction = 'DR'
               AND d.txn_ts > b.txn_ts AND d.txn_ts <= datetime(b.txn_ts, '+48 hours')) AS out_48h
    FROM big b
)
SELECT 'R2_PASS_THROUGH', account_id, MIN(substr(txn_ts, 1, 10)), COUNT(*), ROUND(SUM(amount_inr), 2),
       COUNT(*) || ' large credits with 80%+ moved out within 48 hours'
FROM ev WHERE out_48h >= 0.8 * amount_inr
GROUP BY account_id HAVING COUNT(*) >= 2;

-- R3 High-risk jurisdiction: SWIFT transfer of Rs 1 lakh+ to or from a listed country.
INSERT INTO alerts_raw
SELECT 'R3_HIGH_RISK_JURISDICTION', t.account_id, MIN(t.txn_date), COUNT(*), ROUND(SUM(t.amount_inr), 2),
       'SWIFT with ' || GROUP_CONCAT(DISTINCT t.counterparty_country)
FROM txn_clean t JOIN ref_high_risk_countries h ON h.country_code = t.counterparty_country
WHERE t.channel = 'SWIFT' AND t.amount_inr >= 100000
GROUP BY t.account_id;

-- R4 Dormant reactivation: Rs 2 lakh+ transaction after 180+ days with no activity.
INSERT INTO alerts_raw
WITH s AS (
    SELECT account_id, txn_date, amount_inr,
           LAG(txn_date) OVER (PARTITION BY account_id ORDER BY txn_ts) AS prev_date
    FROM txn_clean
)
SELECT 'R4_DORMANT_REACTIVATION', account_id, MIN(txn_date), COUNT(*), ROUND(SUM(amount_inr), 2),
       'Large transaction after ' || CAST(MAX(julianday(txn_date) - julianday(prev_date)) AS INTEGER) || ' days inactive'
FROM s
WHERE prev_date IS NOT NULL AND julianday(txn_date) - julianday(prev_date) >= 180 AND amount_inr >= 200000
GROUP BY account_id;

-- Risk-based prioritisation: rule weight x customer risk, plus PEP uplift.
DROP TABLE IF EXISTS alerts;
CREATE TABLE alerts AS
WITH scored AS (
    SELECT r.*, a.customer_id, c.segment, c.risk_rating, COALESCE(c.pep_flag, 0) AS pep_flag,
           (CASE r.rule_id WHEN 'R3_HIGH_RISK_JURISDICTION' THEN 5 WHEN 'R2_PASS_THROUGH' THEN 4 ELSE 3 END)
           * (CASE c.risk_rating WHEN 'High' THEN 1.5 WHEN 'Low' THEN 1.0 ELSE 1.2 END)
           + 2 * COALESCE(c.pep_flag, 0) AS risk_score
    FROM alerts_raw r
    JOIN accounts a ON a.account_id = r.account_id
    LEFT JOIN customers c ON c.customer_id = a.customer_id
)
SELECT 'AL' || printf('%04d', ROW_NUMBER() OVER (ORDER BY risk_score DESC, account_id)) AS alert_id,
       *,
       CASE WHEN risk_score >= 6 THEN 'High' WHEN risk_score >= 4 THEN 'Medium' ELSE 'Low' END AS priority
FROM scored;

-- Cash transaction report candidates: monthly cash deposits above Rs 10 lakh (regulatory reporting, not an alert).
DROP TABLE IF EXISTS ctr_report;
CREATE TABLE ctr_report AS
SELECT account_id, month, COUNT(*) AS cash_deposits, ROUND(SUM(amount_inr), 2) AS cash_total
FROM txn_clean
WHERE channel = 'CASH' AND direction = 'CR'
GROUP BY account_id, month
HAVING SUM(amount_inr) > 1000000;
