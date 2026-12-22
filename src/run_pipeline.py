"""Load the simulated data into SQLite, run the SQL checks, export results and charts.

Steps
  1. load CSVs into outputs/bank.db
  2. run sql/01..04 (staging, data quality, monitoring rules, reconciliation)
  3. export outputs/*.csv and outputs/summary.json
  4. score the rules against the planted cases (data/planted_cases.csv), which the SQL never reads
  5. save charts/*.png
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA, SQL, OUT, CHARTS = ROOT / "data", ROOT / "sql", ROOT / "outputs", ROOT / "charts"

TABLES = ["customers", "accounts", "opening_balances", "transactions_feed", "ledger_month_end",
          "ref_high_risk_countries", "ref_countries", "ref_channels"]
RULE_FOR = {"STRUCTURING": "R1_STRUCTURING", "PASS_THROUGH": "R2_PASS_THROUGH",
            "HIGH_RISK_JURISDICTION": "R3_HIGH_RISK_JURISDICTION", "DORMANT_REACTIVATION": "R4_DORMANT_REACTIVATION"}


def load(con: sqlite3.Connection) -> None:
    for t in TABLES:
        pd.read_csv(DATA / f"{t}.csv", keep_default_na=True).to_sql(t, con, index=False, if_exists="replace")
    con.execute("CREATE INDEX idx_feed_acct ON transactions_feed (account_id)")


def run_sql(con: sqlite3.Connection) -> dict:
    timings = {}
    for f in sorted(SQL.glob("*.sql")):
        t0 = time.perf_counter()
        con.executescript(f.read_text())
        timings[f.name] = round(time.perf_counter() - t0, 2)
    return timings


def evaluate(alerts: pd.DataFrame, ctr: pd.DataFrame) -> pd.DataFrame:
    planted = pd.read_csv(DATA / "planted_cases.csv")
    rows = []
    for typ, rule in RULE_FOR.items():
        truth = set(planted.loc[planted.typology == typ, "account_id"])
        hit = set(alerts.loc[alerts.rule_id == rule, "account_id"])
        rows.append(_score(rule, truth, hit))
    truth = set(planted.loc[planted.typology == "CASH_ABOVE_CTR_THRESHOLD", "account_id"])
    rows.append(_score("CTR_CASH_ABOVE_10L", truth, set(ctr.account_id)))
    return pd.DataFrame(rows)


def _score(rule, truth, hit):
    tp = len(truth & hit)
    return {"rule": rule, "planted_cases": len(truth), "flagged_accounts": len(hit), "detected": tp,
            "missed": len(truth - hit), "other_flags": len(hit - truth),
            "recall": round(tp / len(truth), 3) if truth else None,
            "precision": round(tp / len(hit), 3) if hit else None}


def charts(dq, alerts, recon) -> None:
    CHARTS.mkdir(exist_ok=True)
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})

    d = dq.sort_values("failed")
    fig, ax = plt.subplots(figsize=(9, 5.2))
    bars = ax.barh(d.check_id + "  " + d.description, d.failed, color="#3b6ea5")
    ax.bar_label(bars, padding=3, fontsize=9)
    ax.set_title("Data-quality checks: failing records (simulated data)")
    ax.set_xlabel("Failing records")
    fig.tight_layout(); fig.savefig(CHARTS / "dq_scorecard.png", dpi=150); plt.close(fig)

    p = alerts.pivot_table(index="rule_id", columns="priority", values="alert_id", aggfunc="count", fill_value=0)
    p = p.reindex(columns=[c for c in ["High", "Medium", "Low"] if c in p.columns])
    fig, ax = plt.subplots(figsize=(8, 4))
    p.plot.barh(stacked=True, ax=ax, color={"High": "#b03a2e", "Medium": "#e59866", "Low": "#aab7b8"})
    ax.set_title("Monitoring alerts by rule and priority"); ax.set_xlabel("Alerts"); ax.set_ylabel("")
    fig.tight_layout(); fig.savefig(CHARTS / "alerts_by_rule.png", dpi=150); plt.close(fig)

    r = recon.groupby("likely_cause").agg(breaks=("account_id", "count"), value=("difference", lambda s: s.abs().sum()))
    fig, ax = plt.subplots(figsize=(8, 3.6))
    bars = ax.barh(r.index, r.breaks, color="#5d6d7e")
    ax.bar_label(bars, labels=[f"{b} breaks | Rs {v/1e5:.2f} L" for b, v in zip(r.breaks, r.value)], padding=3, fontsize=9)
    ax.set_title("Feed vs. ledger reconciliation breaks by likely cause")
    ax.set_xlabel("Account-months with a break")
    fig.tight_layout(); fig.savefig(CHARTS / "recon_breaks.png", dpi=150); plt.close(fig)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    db = OUT / "bank.db"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    load(con)
    timings = run_sql(con)

    dq = pd.read_sql("SELECT *, ROUND(100.0 * (population - failed) / population, 2) AS pass_rate_pct FROM dq_results", con)
    alerts = pd.read_sql("SELECT * FROM alerts ORDER BY risk_score DESC, account_id", con)
    ctr = pd.read_sql("SELECT * FROM ctr_report ORDER BY cash_total DESC", con)
    recon = pd.read_sql("SELECT * FROM recon ORDER BY ABS(difference) DESC", con)
    perf = evaluate(alerts, ctr)

    counts = con.execute("SELECT (SELECT COUNT(*) FROM transactions_feed), (SELECT COUNT(*) FROM txn_clean)").fetchone()
    summary = {
        "data": "SIMULATED - fictional bank, FY2025-26 (Apr 2025 - Mar 2026), INR",
        "feed_rows": counts[0], "clean_rows": counts[1], "rows_excluded": counts[0] - counts[1],
        "customers": int(pd.read_sql("SELECT COUNT(*) n FROM customers", con).n[0]),
        "accounts": int(pd.read_sql("SELECT COUNT(*) n FROM accounts", con).n[0]),
        "dq_checks": len(dq), "dq_failing_records": int(dq.failed.sum()),
        "alerts": len(alerts), "alerts_by_priority": alerts.priority.value_counts().to_dict(),
        "ctr_account_months": len(ctr),
        "recon_breaks": len(recon), "recon_break_value_inr": round(float(recon.difference.abs().sum()), 2),
        "recon_breaks_by_cause": recon.likely_cause.value_counts().to_dict(),
        "planted_cases": int(perf.planted_cases.sum()), "planted_detected": int(perf.detected.sum()),
        "sql_seconds": timings,
    }
    dq.to_csv(OUT / "dq_scorecard.csv", index=False)
    alerts.to_csv(OUT / "alerts.csv", index=False)
    ctr.to_csv(OUT / "ctr_report.csv", index=False)
    recon.to_csv(OUT / "recon_breaks.csv", index=False)
    perf.to_csv(OUT / "rule_performance.csv", index=False)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2))
    charts(dq, alerts, recon)
    con.close()

    print(dq[["check_id", "description", "population", "failed", "pass_rate_pct"]].to_string(index=False))
    print()
    print(perf.to_string(index=False))
    print()
    print(json.dumps({k: v for k, v in summary.items() if k != "sql_seconds"}, indent=2))
    print("SQL seconds:", timings)


if __name__ == "__main__":
    main()
