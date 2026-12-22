"""Streamlit dashboard over the pipeline outputs.  Run:  streamlit run dashboard/app.py
All data is SIMULATED (fictional bank, FY2025-26, INR)."""
import json
from pathlib import Path

import pandas as pd
import streamlit as st

OUT = Path(__file__).resolve().parents[1] / "outputs"

st.set_page_config(page_title="Financial Crime Data Quality & Monitoring", layout="wide")
st.title("Financial Crime Data Quality & Transaction Monitoring")
st.caption("Simulated data: fictional retail bank, FY2025-26 (Apr 2025 - Mar 2026), INR")

summary = json.loads((OUT / "summary.json").read_text())
dq = pd.read_csv(OUT / "dq_scorecard.csv")
alerts = pd.read_csv(OUT / "alerts.csv")
recon = pd.read_csv(OUT / "recon_breaks.csv")
ctr = pd.read_csv(OUT / "ctr_report.csv")
perf = pd.read_csv(OUT / "rule_performance.csv")

c = st.columns(5)
c[0].metric("Feed rows", f"{summary['feed_rows']:,}", f"-{summary['rows_excluded']} excluded", delta_color="off")
c[1].metric("DQ checks failing", f"{(dq.failed > 0).sum()} of {len(dq)}", f"{summary['dq_failing_records']} records", delta_color="off")
c[2].metric("Monitoring alerts", summary["alerts"], f"{summary['alerts_by_priority'].get('High', 0)} high priority", delta_color="off")
c[3].metric("Recon breaks", summary["recon_breaks"], f"Rs {summary['recon_break_value_inr'] / 1e5:,.1f} L", delta_color="off")
c[4].metric("CTR candidates", summary["ctr_account_months"], "account-months", delta_color="off")

tab_dq, tab_al, tab_rc, tab_perf = st.tabs(["Data quality", "Alerts", "Reconciliation", "Rule performance"])

with tab_dq:
    dims = st.multiselect("Dimension", sorted(dq.dimension.unique()), default=sorted(dq.dimension.unique()))
    view = dq[dq.dimension.isin(dims)]
    st.bar_chart(view.set_index("check_id")["failed"])
    st.dataframe(view, hide_index=True, width="stretch")

with tab_al:
    l, r = st.columns(2)
    rules = l.multiselect("Rule", sorted(alerts.rule_id.unique()), default=sorted(alerts.rule_id.unique()))
    prios = r.multiselect("Priority", ["High", "Medium", "Low"], default=["High", "Medium", "Low"])
    view = alerts[alerts.rule_id.isin(rules) & alerts.priority.isin(prios)]
    st.bar_chart(view.groupby(["rule_id", "priority"]).size().unstack(fill_value=0))
    st.dataframe(view[["alert_id", "priority", "risk_score", "rule_id", "account_id", "customer_id", "segment",
                       "risk_rating", "pep_flag", "first_seen", "txn_count", "total_amount", "detail"]],
                 hide_index=True, width="stretch")
    st.subheader("Cash transaction report candidates (monthly cash deposits above Rs 10 lakh)")
    st.dataframe(ctr, hide_index=True, width="stretch")

with tab_rc:
    by = recon.assign(abs_diff=recon.difference.abs()).groupby("likely_cause").agg(
        breaks=("account_id", "count"), value_inr=("abs_diff", "sum")).sort_values("breaks", ascending=False)
    st.bar_chart(by["breaks"])
    st.dataframe(by.round(2), width="stretch")
    cause = st.selectbox("Show breaks for", ["All"] + list(by.index))
    st.dataframe(recon if cause == "All" else recon[recon.likely_cause == cause], hide_index=True, width="stretch")

with tab_perf:
    st.write("Rules scored against the cases planted in the simulated data (the SQL never reads the planted list).")
    st.dataframe(perf, hide_index=True, width="stretch")
