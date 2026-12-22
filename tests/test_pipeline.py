"""Tests: run with  python -m unittest discover tests  (or pytest).

1. End-to-end: every data-quality count equals what the generator planted, every planted
   financial-crime case is detected, and the SQL reconciliation matches an independent pandas
   calculation account-month by account-month.
2. Rule edges on small hand-built data (3 vs 4 deposits, 79% vs 81% moved out, 179 vs 180 days ...).
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql"

DQ_TO_TRUTH = {
    "DQ01": "missing_risk_rating", "DQ02": "missing_kyc_date", "DQ03": "missing_pan",
    "DQ04": "non_positive_amount", "DQ05": "out_of_period", "DQ06": "invalid_channel",
    "DQ07": "invalid_country", "DQ08": "duplicate_txn_rows", "DQ09": "orphan_account_txns",
    "DQ10": "orphan_accounts", "DQ11": "txn_after_close", "DQ12": "pep_not_high_risk",
    "DQ13": "kyc_overdue", "DQ14": "cash_over_50k_without_pan",
}


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, str(ROOT / "src" / "generate_data.py")], check=True, capture_output=True)
        subprocess.run([sys.executable, str(ROOT / "src" / "run_pipeline.py")], check=True, capture_output=True)
        cls.truth = json.loads((ROOT / "data" / "ground_truth.json").read_text())
        cls.dq = pd.read_csv(ROOT / "outputs" / "dq_scorecard.csv").set_index("check_id")
        cls.perf = pd.read_csv(ROOT / "outputs" / "rule_performance.csv")
        cls.recon = pd.read_csv(ROOT / "outputs" / "recon_breaks.csv")

    def test_every_dq_count_matches_planted(self):
        for check, key in DQ_TO_TRUTH.items():
            with self.subTest(check=check):
                self.assertEqual(int(self.dq.loc[check, "failed"]), self.truth["counts"][key])

    def test_every_planted_case_detected(self):
        self.assertTrue((self.perf.missed == 0).all(), self.perf.to_string())

    def test_reconciliation_matches_pandas(self):
        sql_breaks = set(self.recon.account_id + "|" + self.recon.month)
        self.assertEqual(sql_breaks, set(self.truth["expected_recon_breaks"]))

    def test_clean_table_has_no_defects(self):
        con = sqlite3.connect(ROOT / "outputs" / "bank.db")
        dup, bad = con.execute(
            "SELECT COUNT(*) - COUNT(DISTINCT txn_id), SUM(amount_inr <= 0) FROM txn_clean").fetchone()
        con.close()
        self.assertEqual((dup, bad), (0, 0))


def mini_db(txns: list[tuple]) -> sqlite3.Connection:
    """Tiny database with one Low-risk retail customer and account A1."""
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE customers (customer_id, segment, risk_rating, pep_flag, residence_country,
                                onboarding_date, kyc_last_reviewed, pan_on_file);
        INSERT INTO customers VALUES ('C1','Retail','Low',0,'IN','2020-01-01','2025-01-01',1);
        CREATE TABLE accounts (account_id, customer_id, account_type, open_date, status, close_date, branch);
        INSERT INTO accounts VALUES ('A1','C1','Savings','2020-01-01','Active',NULL,'Jaipur');
        CREATE TABLE ref_channels (channel);
        INSERT INTO ref_channels VALUES ('CASH'),('NEFT'),('RTGS'),('IMPS'),('UPI'),('SWIFT');
        CREATE TABLE ref_high_risk_countries (country_code); INSERT INTO ref_high_risk_countries VALUES ('IR');
        CREATE TABLE transactions_feed (txn_id, account_id, txn_ts, amount_inr REAL, direction, channel, counterparty_country);
    """)
    con.executemany("INSERT INTO transactions_feed VALUES (?,?,?,?,?,?,?)",
                    [(f"T{i}", "A1", ts, amt, d, ch, cc) for i, (ts, amt, d, ch, cc) in enumerate(txns)])
    con.executescript((SQL / "01_staging.sql").read_text())
    con.executescript((SQL / "03_aml_rules.sql").read_text())
    return con


def rules(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT rule_id FROM alerts")}


class RuleEdges(unittest.TestCase):
    def test_structuring_needs_four_in_seven_days(self):
        three = [(f"2025-06-0{d} 10:00:00", 45000, "CR", "CASH", "IN") for d in (1, 2, 3)]
        self.assertNotIn("R1_STRUCTURING", rules(mini_db(three)))
        four = three + [("2025-06-07 10:00:00", 45000, "CR", "CASH", "IN")]
        self.assertIn("R1_STRUCTURING", rules(mini_db(four)))
        spread = three + [("2025-06-08 10:00:00", 45000, "CR", "CASH", "IN")]  # 8 days apart
        self.assertNotIn("R1_STRUCTURING", rules(mini_db(spread)))

    def test_structuring_ignores_amounts_at_or_above_50k(self):
        rows = [(f"2025-06-0{d} 10:00:00", 50000, "CR", "CASH", "IN") for d in (1, 2, 3, 4)]
        self.assertNotIn("R1_STRUCTURING", rules(mini_db(rows)))

    def test_pass_through_threshold_and_window(self):
        def event(day, out_share, hours):
            t0 = datetime(2025, 7, day, 10)
            fmt = "%Y-%m-%d %H:%M:%S"
            return [(t0.strftime(fmt), 500000, "CR", "NEFT", "IN"),
                    ((t0 + timedelta(hours=hours)).strftime(fmt), 500000 * out_share, "DR", "IMPS", "IN")]
        self.assertIn("R2_PASS_THROUGH", rules(mini_db(event(1, 0.81, 30) + event(10, 0.9, 47))))
        self.assertNotIn("R2_PASS_THROUGH", rules(mini_db(event(1, 0.79, 30) + event(10, 0.79, 30))))
        self.assertNotIn("R2_PASS_THROUGH", rules(mini_db(event(1, 0.9, 49) + event(10, 0.9, 49))))
        self.assertNotIn("R2_PASS_THROUGH", rules(mini_db(event(1, 0.9, 30))))  # only one event

    def test_high_risk_jurisdiction(self):
        self.assertIn("R3_HIGH_RISK_JURISDICTION", rules(mini_db([("2025-08-01 10:00:00", 100000, "DR", "SWIFT", "IR")])))
        self.assertNotIn("R3_HIGH_RISK_JURISDICTION", rules(mini_db([("2025-08-01 10:00:00", 99999, "DR", "SWIFT", "IR")])))
        self.assertNotIn("R3_HIGH_RISK_JURISDICTION", rules(mini_db([("2025-08-01 10:00:00", 500000, "DR", "SWIFT", "GB")])))

    def test_dormant_reactivation_gap(self):
        base = [("2025-04-01 10:00:00", 1000, "CR", "UPI", "IN")]
        self.assertIn("R4_DORMANT_REACTIVATION", rules(mini_db(base + [("2025-09-28 10:00:00", 300000, "CR", "NEFT", "IN")])))  # 180 days
        self.assertNotIn("R4_DORMANT_REACTIVATION", rules(mini_db(base + [("2025-09-27 10:00:00", 300000, "CR", "NEFT", "IN")])))  # 179 days

    def test_duplicates_and_invalid_rows_excluded_before_rules(self):
        con = mini_db([("2026-05-01 10:00:00", 500000, "DR", "SWIFT", "IR"),   # outside period
                       ("2025-08-01 10:00:00", -500000, "DR", "SWIFT", "IR")])  # negative amount
        self.assertEqual(rules(con), set())
        self.assertEqual(con.execute("SELECT COUNT(*) FROM txn_clean").fetchone()[0], 0)

    def test_ctr_report_above_10_lakh(self):
        rows = [(f"2025-10-{d:02d} 10:00:00", 2_00_000, "CR", "CASH", "IN") for d in range(1, 6)]
        self.assertEqual(mini_db(rows).execute("SELECT COUNT(*) FROM ctr_report").fetchone()[0], 0)  # exactly 10 lakh
        rows.append(("2025-10-06 10:00:00", 1, "CR", "CASH", "IN"))
        self.assertEqual(mini_db(rows).execute("SELECT COUNT(*) FROM ctr_report").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
