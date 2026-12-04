"""
ets_replay.py -- cache-based replay of the existing live-engine research study, used ONLY as the
Phase 2 reproduction gate ("harness reproduces one known engine result before anything new is trusted").

Reference: Sharpe/backtest results/backtest_vol_sizing_nseall.py (stage 1 + EQUAL sizing + NIFTY500 curve),
full run run_2026-10-22_17-34-43_vol_sizing_nseall/summary.csv.
Replays the same selection rules from the stored weekly rankings instead of recomputing them.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

REFERENCE = {   # run_2026-10-22_17-34-43_vol_sizing_nseall/summary.csv
    "EQUAL": {"CAGR%": 24.385110396016852, "AnnVol%": 20.48222569713397, "MaxDD%": -29.951512924154766,
              "FinalEquity": 14328998.899948316},
    "BASELINE": {"CAGR%": 23.80046331437049, "AnnVol%": 19.499341449076603, "MaxDD%": -28.29411549175751,
                 "FinalEquity": 13732566.109346854},
    "NIFTY500": {"CAGR%": 11.782610765235058, "AnnVol%": 16.071920392598628, "MaxDD%": -34.39424036684555,
                 "FinalEquity": 5464583.87875615},
}


def replay_live_equal(sd, min_n=5, max_n=25, entry_thr=0.40, full_score=0.75, rel_dd=-20, rank_buf=75,
                      min_hold=28, friction=0.002, liquid_yield=0.06, start_equity=2_000_000.0,
                      rfr=0.07, hold_cap=1.0):
    px = sd.prices
    vd = sd.valid_dates
    base_wt = 1.0 / max_n
    cash_wk = (1.0 + liquid_yield) ** (1 / 52) - 1.0
    recs = sd.records
    portfolio = {}                      # ticker -> entry date
    rows = []
    prev = {}
    equity = start_equity
    nifty_eq, nifty_curve = start_equity, []
    for k, rec in enumerate(recs):
        t_date = rec["date"]
        next_date = vd[vd.index(t_date) + 1]
        df = rec["df"]
        score = rec["regime_score"]
        dyn_n = int(min_n + min(score / full_score, 1.0) * (max_n - min_n))
        allow_new = score >= entry_thr
        kept = []
        for t, entry in portfolio.items():
            held = (t_date - entry).days
            row = df.loc[t] if t in df.index else None
            rank_v = row["RANK"] if row is not None else np.nan
            pct = row["PCT_FROM_52H"] if row is not None else np.nan
            rdd = row["REL_52H_DD"] if row is not None else np.nan
            if pd.notna(pct) and pct < -25:
                continue
            if pd.isna(rank_v):
                continue
            if pd.notna(rdd) and rdd < rel_dd:
                if held >= min_hold:
                    continue
                kept.append(t)
            elif rank_v > rank_buf:
                if held >= min_hold:
                    continue
                kept.append(t)
            else:
                kept.append(t)
        new = []
        if allow_new:
            ranked = df[df["RANK"].notna()].sort_values("RANK")
            new = [t for t in ranked.head(dyn_n).index if t not in set(kept)]
        tickers = kept + new
        portfolio = {t: (portfolio[t] if t in portfolio else t_date) for t in tickers}

        w = {t: base_wt for t in tickers}
        eq_w = sum(w.values())
        if eq_w > hold_cap:
            w = {t: x * hold_cap / eq_w for t, x in w.items()}
            eq_w = hold_cap
        ret = {}
        for t in w:
            sp, ep = px.at[t_date, t], px.at[next_date, t]
            ret[t] = float(ep / sp - 1.0) if sp and np.isfinite(sp) and np.isfinite(ep) else 0.0
        gross = sum(w[t] * ret[t] for t in w) + max(0.0, 1.0 - eq_w) * cash_wk
        if not w:
            gross = cash_wk
        abs_chg = sum(abs(w.get(t, 0.0) - prev.get(t, 0.0)) for t in set(w) | set(prev))
        net = gross - abs_chg * friction
        equity *= (1 + net)
        rows.append({"date": t_date, "net_ret": net, "equity": equity, "eq_weight": eq_w, "n_held": len(w)})
        prev = w
        nifty_eq *= float(sd.nifty.at[next_date] / sd.nifty.at[t_date])
        nifty_curve.append(nifty_eq)

    sim = pd.DataFrame(rows)
    first, last = recs[0]["date"], vd[vd.index(recs[-1]["date"]) + 1]
    years = (last - first).days / 365.25

    def m(eq, r):
        cagr = ((eq.iloc[-1] / start_equity) ** (1 / years) - 1) * 100
        dd = (eq / eq.cummax() - 1.0).min() * 100
        return {"CAGR%": cagr, "AnnVol%": np.std(r, ddof=1) * np.sqrt(52) * 100, "MaxDD%": dd,
                "FinalEquity": eq.iloc[-1]}

    nifty_ret = np.diff(np.concatenate([[start_equity], nifty_curve])) / np.concatenate([[start_equity], nifty_curve[:-1]])
    return {"EQUAL": m(sim["equity"], sim["net_ret"].values),
            "NIFTY500": m(pd.Series(nifty_curve), nifty_ret), "sim": sim}


def compare(result: dict, ref: dict = REFERENCE):
    out = []
    for name in ("EQUAL", "NIFTY500"):
        for k in ("CAGR%", "AnnVol%", "MaxDD%", "FinalEquity"):
            a, b = result[name][k], ref[name][k]
            out.append({"series": name, "metric": k, "replay": a, "reference": b, "diff": a - b,
                        "rel_diff%": (a / b - 1) * 100 if b else np.nan})
    return pd.DataFrame(out)
