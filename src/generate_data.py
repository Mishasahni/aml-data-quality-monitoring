"""Generate SIMULATED retail-bank data for the data-quality and AML monitoring project.

Everything here is fictional and generated with a fixed seed. The bank, customers and
transactions do not represent any real institution or person.

The generator plants two kinds of known problems so the checks can be measured:
  * data-quality issues (missing KYC fields, duplicates, invalid values, broken links ...)
  * financial-crime patterns (structuring, pass-through, high-risk jurisdictions,
    dormant-account reactivation, cash above the reporting threshold)

What was planted is written to data/ground_truth.json and data/planted_cases.csv.
The SQL checks never read those files; tests/ compare the two.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 42
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

PERIOD_START = date(2025, 4, 1)
PERIOD_END = date(2026, 3, 31)  # also the "as-of" date for KYC checks
MONTHS = pd.period_range("2025-04", "2026-03", freq="M")
N_CUSTOMERS = 1500

HIGH_RISK_COUNTRIES = ["IR", "KP", "MM"]  # illustrative list, kept in data/ref_high_risk_countries.csv
NORMAL_FOREIGN = ["GB", "US", "SG", "AE"]
VALID_COUNTRIES = ["IN"] + NORMAL_FOREIGN + HIGH_RISK_COUNTRIES
CHANNELS = ["CASH", "NEFT", "RTGS", "IMPS", "UPI", "SWIFT"]
KYC_YEARS = {"High": 2, "Medium": 8, "Low": 10}  # periodic KYC update cycle by risk rating

rng = np.random.default_rng(SEED)


def rand_ts(d0: date, d1: date) -> datetime:
    """Random timestamp between two dates (inclusive), business-ish hours."""
    days = (d1 - d0).days
    d = d0 + timedelta(days=int(rng.integers(0, days + 1)))
    return datetime(d.year, d.month, d.day, int(rng.integers(8, 21)), int(rng.integers(0, 60)), int(rng.integers(0, 60)))


def month_bounds(p: pd.Period) -> tuple[date, date]:
    return p.start_time.date(), p.end_time.date()


# ---------------------------------------------------------------- customers
def make_customers() -> pd.DataFrame:
    ids = [f"C{n:05d}" for n in range(1, N_CUSTOMERS + 1)]
    segment = rng.choice(["Retail", "SME", "HNI"], N_CUSTOMERS, p=[0.84, 0.12, 0.04])
    risk = rng.choice(["Low", "Medium", "High"], N_CUSTOMERS, p=[0.70, 0.22, 0.08])
    pep = np.zeros(N_CUSTOMERS, dtype=int)
    high_idx = np.where(risk == "High")[0]
    pep[rng.choice(high_idx, 12, replace=False)] = 1
    country = np.where(rng.random(N_CUSTOMERS) < 0.03, rng.choice(NORMAL_FOREIGN, N_CUSTOMERS), "IN")
    onboard = [PERIOD_START - timedelta(days=int(rng.integers(30, 15 * 365))) for _ in ids]
    kyc = []
    for r, ob in zip(risk, onboard):
        window_days = KYC_YEARS[r] * 365 - 20
        earliest = max(ob, PERIOD_END - timedelta(days=window_days))
        span = (PERIOD_END - earliest).days
        kyc.append(earliest + timedelta(days=int(rng.integers(0, max(span, 1)))))
    return pd.DataFrame({
        "customer_id": ids,
        "segment": segment,
        "risk_rating": risk,
        "pep_flag": pep,
        "residence_country": country,
        "onboarding_date": onboard,
        "kyc_last_reviewed": kyc,
        "pan_on_file": 1,
    })


# ---------------------------------------------------------------- accounts
def make_accounts(cust: pd.DataFrame) -> pd.DataFrame:
    rows = []
    n = 0
    for c in cust.itertuples():
        k = 2 if rng.random() < 0.18 else 1
        for _ in range(k):
            n += 1
            if c.segment == "SME":
                atype = "Current"
            elif c.segment == "HNI":
                atype = rng.choice(["Savings", "Current"])
            else:
                atype = "Savings"
            open_d = c.onboarding_date + timedelta(days=int(rng.integers(0, 200)))
            open_d = min(open_d, PERIOD_START - timedelta(days=1))
            rows.append({
                "account_id": f"A{n:06d}", "customer_id": c.customer_id, "account_type": atype,
                "open_date": open_d, "status": "Active", "close_date": None,
                "branch": rng.choice(["Mumbai", "Chennai", "Bengaluru", "Delhi", "Jaipur", "Hyderabad", "Pune"]),
                "opening_balance": round(float(rng.uniform(5_000, 4_00_000 if c.segment != "Retail" else 1_50_000)), 2),
            })
    acc = pd.DataFrame(rows)
    # ~2% of accounts close during the year
    closing = rng.choice(acc.index, int(len(acc) * 0.02), replace=False)
    for i in closing:
        acc.at[i, "status"] = "Closed"
        acc.at[i, "close_date"] = date(2025, 10, 1) + timedelta(days=int(rng.integers(0, 150)))
    return acc


# ---------------------------------------------------------------- normal activity
def tx(account_id, ts, amount, direction, channel, cp_country="IN"):
    return {"account_id": account_id, "txn_ts": ts, "amount_inr": round(float(amount), 2),
            "direction": direction, "channel": channel, "counterparty_country": cp_country}


def normal_month(a, seg, p: pd.Period, cash_ok: bool = True) -> list[dict]:
    d0, d1 = month_bounds(p)
    if pd.notna(a.close_date):
        if d0 >= a.close_date:
            return []
        d1 = min(d1, a.close_date - timedelta(days=1))
    out = []
    if seg == "Retail":
        if rng.random() < 0.8:
            out.append(tx(a.account_id, rand_ts(d0, min(d0 + timedelta(days=4), d1)), rng.uniform(25_000, 1_50_000), "CR", "NEFT"))
        for _ in range(int(rng.integers(0, 3))):
            out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(200, 15_000), "CR", rng.choice(["UPI", "IMPS"])))
        if cash_ok and rng.random() < 0.10:
            out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(2_000, 30_000), "CR", "CASH"))
        credits = sum(t["amount_inr"] for t in out)
        n_deb = int(rng.integers(4, 11))
        weights = rng.dirichlet(np.ones(n_deb)) * credits * rng.uniform(0.70, 0.95)
        for w in weights:
            ch = rng.choice(["UPI", "IMPS", "NEFT", "CASH"], p=[0.6, 0.15, 0.15, 0.10])
            out.append(tx(a.account_id, rand_ts(d0, d1), max(w, 50), "DR", ch))
    elif seg == "SME":
        for _ in range(int(rng.integers(6, 16))):
            out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(5_000, 1_80_000), "CR", rng.choice(["NEFT", "IMPS", "UPI", "RTGS"], p=[0.45, 0.25, 0.2, 0.1])))
        if cash_ok:
            for _ in range(int(rng.integers(0, 5))):
                out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(10_000, 45_000), "CR", "CASH"))
        credits = sum(t["amount_inr"] for t in out)
        n_deb = int(rng.integers(6, 16))
        for w in rng.dirichlet(np.ones(n_deb)) * credits * rng.uniform(0.75, 0.97):
            out.append(tx(a.account_id, rand_ts(d0, d1), max(w, 500), "DR", rng.choice(["NEFT", "IMPS", "RTGS", "UPI"])))
    else:  # HNI
        for _ in range(int(rng.integers(1, 4))):
            out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(1_00_000, 12_00_000), "CR", rng.choice(["RTGS", "NEFT"])))
        if rng.random() < 0.15:
            out.append(tx(a.account_id, rand_ts(d0, d1), rng.uniform(50_000, 6_00_000), rng.choice(["CR", "DR"]), "SWIFT", rng.choice(NORMAL_FOREIGN)))
        credits = sum(t["amount_inr"] for t in out if t["direction"] == "CR")
        n_deb = int(rng.integers(3, 9))
        for w in rng.dirichlet(np.ones(n_deb)) * credits * rng.uniform(0.6, 0.9):
            out.append(tx(a.account_id, rand_ts(d0, d1), max(w, 1_000), "DR", rng.choice(["RTGS", "NEFT", "UPI"])))
    return out


# ---------------------------------------------------------------- planted typologies
def plant_structuring(a, p):
    d0, d1 = month_bounds(p)
    start = d0 + timedelta(days=int(rng.integers(0, (d1 - d0).days - 6)))
    k = int(rng.integers(5, 9))
    return [tx(a.account_id, rand_ts(start, start + timedelta(days=5)), rng.uniform(40_000, 49_900), "CR", "CASH") for _ in range(k)]


def plant_pass_through(a):
    out = []
    for p in rng.choice(MONTHS, int(rng.integers(2, 5)), replace=False):
        d0, d1 = month_bounds(p)
        t0 = rand_ts(d0, d1 - timedelta(days=3))
        amt = rng.uniform(3_00_000, 15_00_000)
        out.append(tx(a.account_id, t0, amt, "CR", rng.choice(["NEFT", "IMPS", "RTGS"])))
        share = rng.uniform(0.85, 0.98)
        parts = rng.dirichlet(np.ones(int(rng.integers(2, 5)))) * amt * share
        for w in parts:
            out.append(tx(a.account_id, t0 + timedelta(hours=float(rng.uniform(1, 40))), w, "DR", rng.choice(["IMPS", "NEFT", "RTGS"])))
    return out


def plant_high_risk(a):
    out = []
    for _ in range(int(rng.integers(1, 4))):
        out.append(tx(a.account_id, rand_ts(PERIOD_START, PERIOD_END), rng.uniform(1_50_000, 20_00_000),
                      rng.choice(["CR", "DR"]), "SWIFT", rng.choice(HIGH_RISK_COUNTRIES)))
    return out


def plant_dormant(a):
    d = date(2026, 1, 1) + timedelta(days=int(rng.integers(0, 60)))
    t0 = datetime(d.year, d.month, d.day, 11, 0, 0)
    amt = rng.uniform(3_00_000, 12_00_000)
    out = [tx(a.account_id, t0, amt, "CR", rng.choice(["NEFT", "RTGS"]))]
    for w in rng.dirichlet(np.ones(3)) * amt * rng.uniform(0.5, 0.9):
        out.append(tx(a.account_id, t0 + timedelta(days=float(rng.uniform(3, 20))), w, "DR", rng.choice(["IMPS", "NEFT"])))
    return out


def plant_ctr(a, p):
    d0, d1 = month_bounds(p)
    return [tx(a.account_id, rand_ts(d0, d1), rng.uniform(60_000, 2_00_000), "CR", "CASH") for _ in range(int(rng.integers(9, 14)))]


def main() -> None:
    DATA.mkdir(exist_ok=True)
    cust = make_customers()
    acc = make_accounts(cust)
    seg_of = dict(zip(cust.customer_id, cust.segment))

    # choose planted accounts (disjoint, active all year)
    open_all_year = acc[acc.status == "Active"].copy()
    open_all_year["segment"] = open_all_year.customer_id.map(seg_of)
    used: set[str] = set()

    def pick(mask, n):
        pool = open_all_year[mask & ~open_all_year.account_id.isin(used)]
        chosen = list(rng.choice(pool.account_id, n, replace=False))
        used.update(chosen)
        return chosen

    plants = {
        "STRUCTURING": pick(open_all_year.segment.isin(["Retail", "SME"]), 25),
        "PASS_THROUGH": pick(open_all_year.segment.isin(["Retail", "SME"]), 20),
        "HIGH_RISK_JURISDICTION": pick(open_all_year.segment.isin(["Retail", "SME", "HNI"]), 12),
        "DORMANT_REACTIVATION": pick(open_all_year.segment == "Retail", 15),
        "CASH_ABOVE_CTR_THRESHOLD": pick(open_all_year.segment == "SME", 8),
    }
    planted_of = {a: k for k, v in plants.items() for a in v}

    # ---------------- true transactions (what core banking actually booked)
    rows = []
    for a in acc.itertuples():
        seg = seg_of[a.customer_id]
        kind = planted_of.get(a.account_id)
        for i, p in enumerate(MONTHS):
            if kind == "DORMANT_REACTIVATION" and i > 0:
                continue  # one normal month, then silent until reactivation
            rows += normal_month(a, seg, p, cash_ok=kind != "STRUCTURING")
        if kind == "STRUCTURING":
            rows += plant_structuring(a, MONTHS[int(rng.integers(0, 12))])
        elif kind == "PASS_THROUGH":
            rows += plant_pass_through(a)
        elif kind == "HIGH_RISK_JURISDICTION":
            rows += plant_high_risk(a)
        elif kind == "DORMANT_REACTIVATION":
            rows += plant_dormant(a)
        elif kind == "CASH_ABOVE_CTR_THRESHOLD":
            rows += plant_ctr(a, MONTHS[int(rng.integers(0, 12))])

    # PAN missing customers with cash deposits above Rs 50,000 (needs PAN under Indian rules)
    eligible = cust[~cust.customer_id.isin(acc[acc.account_id.isin(used)].customer_id)]
    no_pan = list(rng.choice(eligible.customer_id, 25, replace=False))
    cust.loc[cust.customer_id.isin(no_pan), "pan_on_file"] = 0
    pan_cash_cases = []
    for cid in no_pan[:15]:
        a = acc[(acc.customer_id == cid) & (acc.status == "Active")].head(1)
        if a.empty:
            continue
        aid = a.account_id.iloc[0]
        rows.append(tx(aid, rand_ts(PERIOD_START, PERIOD_END), rng.uniform(55_000, 2_00_000), "CR", "CASH"))
        pan_cash_cases.append(aid)

    true = pd.DataFrame(rows).sort_values("txn_ts").reset_index(drop=True)
    true["txn_id"] = [f"T{n:08d}" for n in range(1, len(true) + 1)]
    true = true[["txn_id", "account_id", "txn_ts", "amount_inr", "direction", "channel", "counterparty_country"]]

    # ---------------- ledger: month-end closing balance per account from the TRUE transactions
    t = true.copy()
    t["signed"] = np.where(t.direction == "CR", t.amount_inr, -t.amount_inr)
    t["month"] = pd.to_datetime(t.txn_ts).dt.to_period("M")
    mov = t.groupby(["account_id", "month"]).signed.sum()
    led = []
    for a in acc.itertuples():
        bal = a.opening_balance
        for p in MONTHS:
            bal += mov.get((a.account_id, p), 0.0)
            led.append({"account_id": a.account_id, "month_end": p.end_time.date().isoformat(), "closing_balance": round(bal, 2)})
    ledger = pd.DataFrame(led)

    # ---------------- feed = true transactions + data-quality defects
    feed = true.copy()
    truth: dict = {"counts": {}}
    protected = used | set(pan_cash_cases)  # keep planted cases intact so detection can be measured
    free = feed[~feed.account_id.isin(protected)].index

    drop_idx = rng.choice(free, 40, replace=False)
    dropped = feed.loc[drop_idx]
    feed = feed.drop(drop_idx)
    truth["counts"]["missing_from_feed"] = 40

    dup = feed.sample(120, random_state=SEED)
    feed = pd.concat([feed, dup])
    truth["counts"]["duplicate_txn_rows"] = 120

    bad = feed[~feed.index.isin(dup.index) & feed.index.isin(free)].sample(60, random_state=SEED + 1).index
    zero_idx, neg_idx, chan_idx, ctry_idx = bad[:15], bad[15:30], bad[30:45], bad[45:60]
    feed.loc[zero_idx, "amount_inr"] = 0.0
    feed.loc[neg_idx, "amount_inr"] = -feed.loc[neg_idx, "amount_inr"]
    feed.loc[chan_idx, "channel"] = "UNKNOWN"
    feed.loc[ctry_idx, "counterparty_country"] = rng.choice(["XX", "ZZ", "??"], 15)
    truth["counts"].update(non_positive_amount=30, invalid_channel=15, invalid_country=15)

    extra = []
    n = len(true)
    def new_id():
        nonlocal n
        n += 1
        return f"T{n:08d}"
    for _ in range(20):  # dated after the reporting period
        extra.append({**tx(rng.choice(acc.account_id), rand_ts(date(2026, 4, 5), date(2026, 12, 20)), rng.uniform(500, 50_000), "DR", "UPI"), "txn_id": new_id()})
    for _ in range(18):  # account does not exist
        extra.append({**tx(f"A9{int(rng.integers(10000, 99999))}", rand_ts(PERIOD_START, PERIOD_END), rng.uniform(500, 50_000), "CR", "IMPS"), "txn_id": new_id()})
    closed = acc[acc.status == "Closed"]
    for _ in range(22):  # booked after the account was closed
        a = closed.sample(1, random_state=int(rng.integers(0, 10**6))).iloc[0]
        extra.append({**tx(a.account_id, rand_ts(a.close_date, min(a.close_date + timedelta(days=40), PERIOD_END)), rng.uniform(500, 20_000), "CR", "UPI"), "txn_id": new_id()})
    feed = pd.concat([feed, pd.DataFrame(extra)], ignore_index=True)
    truth["counts"].update(out_of_period=20, orphan_account_txns=18, txn_after_close=22)

    # customer / account defects
    cidx = rng.permutation(cust.index)
    cust.loc[cidx[:40], "risk_rating"] = None
    cust.loc[cidx[40:100], "kyc_last_reviewed"] = None
    od = cidx[100:190]
    for i in od:
        r = cust.at[i, "risk_rating"]
        cust.at[i, "kyc_last_reviewed"] = PERIOD_END - timedelta(days=KYC_YEARS[r] * 365 + int(rng.integers(30, 900)))
    non_high = cust[(cust.pep_flag == 0) & (cust.risk_rating.isin(["Low", "Medium"]))].index
    pep_bad = rng.choice(non_high, 6, replace=False)
    cust.loc[pep_bad, "pep_flag"] = 1
    truth["counts"].update(missing_risk_rating=40, missing_kyc_date=60, kyc_overdue=90, pep_not_high_risk=6,
                           missing_pan=25, cash_over_50k_without_pan=len(pan_cash_cases))
    aidx = rng.choice(acc[~acc.account_id.isin(protected)].index, 10, replace=False)
    acc.loc[aidx, "customer_id"] = [f"C9{int(rng.integers(1000, 9999))}" for _ in aidx]
    truth["counts"]["orphan_accounts"] = 10

    # expected reconciliation breaks, computed in pandas (independent of the SQL)
    f = feed.copy()
    f["signed"] = np.where(f.direction == "CR", f.amount_inr, -f.amount_inr)
    f["month"] = pd.to_datetime(f.txn_ts).dt.to_period("M")
    fm = f[f.month.isin(MONTHS)].groupby(["account_id", "month"]).signed.sum()
    breaks = []
    for (aid, p), v in mov.items():
        if abs(fm.get((aid, p), 0.0) - v) > 0.5:
            breaks.append(f"{aid}|{p}")
    for (aid, p), v in fm.items():
        if (aid, p) not in mov.index and aid in set(acc.account_id) and abs(v) > 0.5:
            breaks.append(f"{aid}|{p}")
    truth["expected_recon_breaks"] = sorted(set(breaks))
    truth["planted_cases"] = plants

    feed = feed.sample(frac=1, random_state=SEED).reset_index(drop=True)
    feed["txn_ts"] = pd.to_datetime(feed.txn_ts).dt.strftime("%Y-%m-%d %H:%M:%S")

    cust.to_csv(DATA / "customers.csv", index=False)
    acc.drop(columns=["opening_balance"]).to_csv(DATA / "accounts.csv", index=False)
    acc[["account_id", "opening_balance"]].to_csv(DATA / "opening_balances.csv", index=False)
    feed.to_csv(DATA / "transactions_feed.csv", index=False)
    ledger.to_csv(DATA / "ledger_month_end.csv", index=False)
    pd.DataFrame({"country_code": HIGH_RISK_COUNTRIES}).to_csv(DATA / "ref_high_risk_countries.csv", index=False)
    pd.DataFrame({"country_code": VALID_COUNTRIES}).to_csv(DATA / "ref_countries.csv", index=False)
    pd.DataFrame({"channel": CHANNELS}).to_csv(DATA / "ref_channels.csv", index=False)
    pd.DataFrame([{"account_id": a, "typology": k} for k, v in plants.items() for a in v]).to_csv(DATA / "planted_cases.csv", index=False)
    (DATA / "ground_truth.json").write_text(json.dumps(truth, indent=2))
    print(f"customers {len(cust):,} | accounts {len(acc):,} | feed rows {len(feed):,} | ledger rows {len(ledger):,}")


if __name__ == "__main__":
    main()
