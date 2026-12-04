"""
SANDBOX simulation - no live code touched.  Regime-score BAND sweep on the NSEAll universe.

Question: should NSEAll use a regime band (entry gate / full-N score) of 0.33 / 0.66 instead of the
N750-derived 0.40 / 0.75?

Engine = the live-faithful engine of sim_regime_nseall_live.py (same weekly ranking cache, same exits,
same entry rule), with two deliberate differences:
  * only "hold" mode is run (blocked period => exits still run, new buys stop; this IS the live
    behaviour - "cash" mode was an earlier convention)
  * HOLD_BUF defaults to the live config value (dashboard_config.json hold_rank_buffer, 90) rather than
    the old 75.  Pass --hold-buf 75 to reproduce the old sim_regime_nseall_live.py numbers exactly
    (validation: live 0.40/0.75 N30 hold must give CAGR 23.3%, MDD -28.5%, final 13,198,891).

Because the regime score only changes the gate and dynamic N, every variant shares the same cached
rankings; variants differ ONLY by (gate, full).  The cache is resumable and is only extended when the
requested --offset has uncached rebalance dates (offset 1 = the other half of the weekly grid).

Not modelled (same as the original sim): min CMP / min market-cap entry flags, EQ-series filter,
survivorship (History_updated_NSEAll holds today's constituents only).

Usage:
    python sim_regime_band_nseall.py <History_updated_NSEAll.xlsx> [--offset 0|1] [--step 2]
                                     [--hold-buf 90] [--max-n 30] [--tag nseall]
"""
import argparse, datetime, os, pickle, sys, warnings
from contextlib import contextmanager

import numpy as np
import pandas as pd

SHARPE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SHARPE_ROOT)
import momentum_lib as ml  # noqa: E402

warnings.filterwarnings("ignore")

ap = argparse.ArgumentParser()
ap.add_argument("file")
ap.add_argument("--tag", default="nseall")
ap.add_argument("--step", type=int, default=2)
ap.add_argument("--offset", type=int, default=0)
ap.add_argument("--hold-buf", type=int, default=90)
ap.add_argument("--max-n", type=int, default=30)
ap.add_argument("--fill", choices=["slots", "topn"], default="slots",
                help="slots = live Sharpe.py (fill open slots up to dynamic N); topn = legacy sim rule")
ap.add_argument("--rank-only", action="store_true", help="only (re)build the ranking cache, then exit")
args = ap.parse_args()

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, f".cache_regnseall_{args.tag}.pkl")

RFR_ANNUAL, TRADING_DAYS, FRICTION = 0.07, 252, 0.002
SHARPE_WINDOWS = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}
MIN_N, MAX_N = 5, args.max_n
MIN_TURNOVER_CR, REL_DD, HOLD_BUF, MIN_HOLD = 1.0, -20, args.hold_buf, 28
STEP, OFFSET = args.step, args.offset
CASH_P = (1.06 ** (STEP / 52)) - 1.0           # 6% p.a. liquid yield per rebalance period
LIVE_W = {"ema50_breadth": 0.35, "ema_trend_breadth": 0.25, "breadth": 0.25, "momentum": 0.15}
LW = (0.35, 0.25, 0.25, 0.15)

GATES = [0.00, 0.20, 0.25, 0.30, 0.33, 0.35, 0.40, 0.45, 0.50]
FULLS = [0.60, 0.66, 0.69, 0.75, 0.85]
VARIANTS = {f"{g:.2f}/{f:.2f}": (g, f) for g in GATES for f in FULLS}
BASE, USER, MINE = "0.40/0.75", "0.33/0.66", "0.33/0.69"


@contextmanager
def suppress_stdout():
    with open(os.devnull, "w") as dn:
        old = sys.stdout
        sys.stdout = dn
        try:
            yield
        finally:
            sys.stdout = old


print(f"Loading {args.file} ...")
prices_df, nifty_series, stock_tickers, dates = ml.load_prices(args.file)
volume_df = ml.load_volume(args.file)
print(f"Tickers {len(stock_tickers)}, dates {len(dates)} ({dates[0]} .. {dates[-1]}), "
      f"volume {'loaded' if volume_df is not None else 'MISSING'}")
dt_idx = pd.DatetimeIndex(dates)
eow = [dates[i] for i in range(len(dt_idx) - 1)
       if dt_idx[i].isocalendar().week != dt_idx[i + 1].isocalendar().week]
eow.append(dates[-1])
valid_dates = [d for d in eow if dates.index(d) >= 252]
valid_dates = valid_dates[OFFSET::STEP]
print(f"Rebalance points: {len(valid_dates)} (step {STEP}, offset {OFFSET})")
pf = prices_df.ffill(axis=1)
nifty_ff = nifty_series.ffill()

# ---------- phase 1: ranking cache (resumable; identical construction to the original sim) ----------
cache = {}
if os.path.exists(CACHE):
    with open(CACHE, "rb") as f:
        cache = pickle.load(f)
    print(f"Loaded cache with {len(cache)} weeks")
KEEP = ["RANK", "COMPOSITE", "PCT_FROM_52H", "REL_52H_DD"]
t0 = datetime.datetime.now()
todo = [d for d in valid_dates[:-1] if d not in cache]
print(f"{len(todo)} rebalance dates need ranking")
for n_done, t_date in enumerate(todo, 1):
    idx = dates.index(t_date)
    sp = prices_df.iloc[:, :idx + 1]
    sv = volume_df.iloc[:, :idx + 1] if volume_df is not None else None
    with suppress_stdout():
        result, rs, det = ml.compute_universe_rankings(
            sp, nifty_series.iloc[:idx + 1], stock_tickers, volume_df=sv,
            min_turnover_cr=MIN_TURNOVER_CR, eq_series_filter=False,
            circuit_filter_enabled=False, circuit_threshold=20,
            stockdb_csv_path=os.path.join(SHARPE_ROOT, "STOCKDB.csv"),
            windows=SHARPE_WINDOWS, trading_days=TRADING_DAYS, rfr_annual=RFR_ANNUAL,
            signal_weights=LIVE_W, min_n=MIN_N, max_n=30, new_entry_threshold=0.40)
    res = result[KEEP].copy()
    pct_mask = res["PCT_FROM_52H"] >= -25
    n_elig = int(pct_mask.sum())
    ec = res.loc[pct_mask, "COMPOSITE"]
    cache[t_date] = {
        "res": res,
        "ema50": det["ema50_score"], "trend": det["ema_trend_score"],
        "breadth": det["breadth_score"], "rs_live": rs,
        "mom": {1.5: float((ec > 1.5).sum()) / max(1, n_elig),
                1.0: float((ec > 1.0).sum()) / max(1, n_elig)},
    }
    if n_done % 20 == 0:
        with open(CACHE + ".tmp", "wb") as f:
            pickle.dump(cache, f)
        os.replace(CACHE + ".tmp", CACHE)
    el = (datetime.datetime.now() - t0).total_seconds()
    sys.stdout.write(f"\r  rank [{n_done}/{len(todo)}] {t_date} elapsed {el:6.0f}s")
    sys.stdout.flush()
if todo:
    with open(CACHE + ".tmp", "wb") as f:
        pickle.dump(cache, f)
    os.replace(CACHE + ".tmp", CACHE)
print("\nRanking cache complete")
if args.rank_only:
    sys.exit(0)

# sanity: the cached components must reproduce the live regime score (35/25/25/15, thr 1.5)
dev = max(abs(LW[0] * c["ema50"] + LW[1] * c["trend"] + LW[2] * c["breadth"] + LW[3] * c["mom"][1.5]
              - c["rs_live"]) for c in (cache[d] for d in valid_dates[:-1]))
print(f"Max |component score - cached live score| = {dev:.2e}")

# ---------- phase 2: strategies ----------
trow = {t: i for i, t in enumerate(prices_df.index)}
PF = pf.values
vol_cache = {}


def get_vol(tk, idx):
    key = (tk, idx)
    if key in vol_cache:
        return vol_cache[key]
    px = prices_df.loc[tk].iloc[:idx + 1].dropna()
    out = None
    if len(px) > 10:
        vols = []
        for w in (252, 189, 126, 63):
            pw = px.iloc[-w:] if len(px) >= w else px
            lr = np.diff(np.log(pw.values))
            if len(lr) > 5:
                vols.append(np.std(lr, ddof=1) * np.sqrt(252))
        if vols and np.mean(vols) > 0:
            out = float(np.mean(vols))
    vol_cache[key] = out
    return out


states = {v: {"port": {}, "equity": 2_000_000.0, "log": []} for v in VARIANTS}
nifty_eq = 2_000_000.0
for i in range(len(valid_dates) - 1):
    t_date, next_date = valid_dates[i], valid_dates[i + 1]
    idx, nidx = dates.index(t_date), dates.index(next_date)
    c = cache[t_date]
    res = c["res"]
    rank_s, comp_s, pct_s, rdd_s = res["RANK"], res["COMPOSITE"], res["PCT_FROM_52H"], res["REL_52H_DD"]
    ranked = rank_s.dropna().index.tolist()
    nifty_ret = nifty_ff.iloc[nidx] / nifty_ff.iloc[idx] - 1.0
    nifty_eq *= 1 + nifty_ret
    score = LW[0] * c["ema50"] + LW[1] * c["trend"] + LW[2] * c["breadth"] + LW[3] * c["mom"][1.5]

    for vname, (gate, full) in VARIANTS.items():
        st = states[vname]
        allow_new = score >= gate
        dyn_n = int(MIN_N + min(score / full, 1.0) * (MAX_N - MIN_N))
        cur = st["port"]
        nxt = []
        for tk, s in cur.items():
            held = (t_date - s["entry_date"]).days
            rk = rank_s.get(tk, np.nan)
            p52 = pct_s.get(tk, np.nan)
            rd = rdd_s.get(tk, np.nan)
            if pd.notna(p52) and p52 < -25:
                continue
            elif pd.isna(rk):
                continue
            elif pd.notna(rd) and rd < REL_DD:
                if held >= MIN_HOLD:
                    continue
                nxt.append(tk)
            elif rk > HOLD_BUF:
                if held >= MIN_HOLD:
                    continue
                nxt.append(tk)
            else:
                nxt.append(tk)
        if allow_new:
            hs = set(nxt)
            if args.fill == "slots":
                slots = dyn_n - len(nxt)
                for t in ranked:
                    if slots <= 0:
                        break
                    if t not in hs:
                        nxt.append(t); slots -= 1
            else:
                nxt.extend([t for t in ranked[:dyn_n] if t not in hs])

        raw = {}
        for tk in nxt:
            cs = comp_s.get(tk, 0.0)
            cs = 0.0 if pd.isna(cs) else cs
            mv = get_vol(tk, idx)
            raw[tk] = cs / mv if mv else cs
        tot = sum(raw.values())
        cap = 1.0 / MAX_N
        actual = {}
        for tk in nxt:
            nw = raw[tk] / tot if tot > 0 else 1.0 / len(nxt)
            actual[tk] = {"entry_date": cur[tk]["entry_date"] if tk in cur else t_date,
                          "weight": min(cap, nw)}

        eq_w = 0.0
        if actual:
            r_ = np.array([trow[t] for t in actual])
            wts = np.array([actual[t]["weight"] for t in actual])
            rets = PF[r_, nidx] / PF[r_, idx] - 1.0
            gross = float(np.nansum(rets * wts)) + max(0.0, 1.0 - wts.sum()) * CASH_P
            eq_w = float(wts.sum())
        else:
            gross = CASH_P
        if pd.isna(gross):
            gross = 0.0
        chg = 0.0
        for tk in set(cur) | set(actual):
            chg += abs((actual[tk]["weight"] if tk in actual else 0.0) -
                       (cur[tk]["weight"] if tk in cur else 0.0))
        net = gross - chg * FRICTION
        st["equity"] *= 1 + net
        st["log"].append({"date": pd.Timestamp(t_date), "score": score, "allow_new": allow_new,
                          "dyn_n": dyn_n, "held": len(actual), "eq_w": eq_w,
                          "turnover": chg / 2 * 100, "net": net, "nifty_ret": nifty_ret,
                          "equity": st["equity"]})
        st["port"] = actual
    sys.stdout.write(f"\r  sim [{i+1}/{len(valid_dates)-1}] {t_date}")
    sys.stdout.flush()
print()

# ---------- reporting ----------
years = (valid_dates[-1] - valid_dates[0]).days / 365.25
ppy = (len(valid_dates) - 1) / years
logs = {v: pd.DataFrame(st["log"]).set_index("date") for v, st in states.items()}


def metrics(df):
    eq = df["equity"]
    cagr = ((eq.iloc[-1] / 2e6) ** (1 / years) - 1) * 100
    mdd = ((eq / eq.cummax()) - 1).min() * 100
    ex = df["net"] - CASH_P
    sharpe = ex.mean() / ex.std(ddof=1) * np.sqrt(ppy)
    return dict(CAGR=cagr, MDD=mdd, Calmar=cagr / abs(mdd), Sharpe=sharpe,
                blocked=int((~df["allow_new"]).sum()), blocked_pct=100 * (~df["allow_new"]).mean(),
                avg_dynN=df["dyn_n"].mean(), at_maxN_pct=100 * (df["dyn_n"] >= MAX_N).mean(),
                avg_held=df["held"].mean(), exposure=100 * df["eq_w"].mean(),
                turnover=df["turnover"].mean(), final=df["equity"].iloc[-1])


summ = pd.DataFrame({v: metrics(df) for v, df in logs.items()}).T
nifty_cagr = ((nifty_eq / 2e6) ** (1 / years) - 1) * 100
print(f"\nPeriods {len(valid_dates)-1}  step {STEP} offset {OFFSET}  hold_buf {HOLD_BUF}  max_n {MAX_N}  "
      f"{valid_dates[0]} .. {valid_dates[-1]}  NIFTY500 CAGR {nifty_cagr:.1f}%")

pd.set_option("display.width", 200)
fmt = {"CAGR": "{:.2f}", "MDD": "{:.1f}", "Calmar": "{:.3f}", "Sharpe": "{:.3f}", "blocked_pct": "{:.1f}",
       "avg_dynN": "{:.1f}", "at_maxN_pct": "{:.1f}", "avg_held": "{:.1f}", "exposure": "{:.1f}",
       "turnover": "{:.1f}"}


def show(names, title):
    t = summ.loc[names, ["CAGR", "MDD", "Calmar", "Sharpe", "blocked_pct", "avg_dynN", "at_maxN_pct",
                         "avg_held", "exposure", "turnover"]].astype(float).copy()
    print(f"\n=== {title} ===")
    print(t.to_string(formatters={k: v.format for k, v in fmt.items()}))


show([BASE, MINE, USER, "0.33/0.75", "0.40/0.66", "0.35/0.66", "0.30/0.66", "0.00/0.75"],
     "KEY VARIANTS (hold mode = live behaviour)")
for metric in ("CAGR", "MDD", "Calmar", "Sharpe"):
    g = summ[metric].astype(float).unstack if False else None
    tbl = pd.DataFrame({f: [float(summ.loc[f"{gt:.2f}/{f:.2f}", metric]) for gt in GATES] for f in FULLS},
                       index=[f"{gt:.2f}" for gt in GATES])
    tbl.columns = [f"full {f:.2f}" for f in FULLS]
    tbl.index.name = "gate"
    print(f"\n=== GRID: {metric} ===")
    print(tbl.to_string(float_format=lambda x: f"{x:.2f}" if metric in ("CAGR", "MDD") else f"{x:.3f}"))

# per-calendar-year returns for key variants
print("\n=== CALENDAR-YEAR RETURNS (%) ===")
keys = [BASE, MINE, USER, "0.33/0.75", "0.00/0.75"]
yr = pd.DataFrame({k: logs[k]["net"].groupby(logs[k].index.year).apply(lambda s: ((1 + s).prod() - 1) * 100)
                   for k in keys})
yr["NIFTY500"] = logs[BASE]["nifty_ret"].groupby(logs[BASE].index.year).apply(lambda s: ((1 + s).prod() - 1) * 100)
print(yr.to_string(float_format=lambda x: f"{x:.1f}"))

# paired block bootstrap of annualised return difference vs baseline
rng = np.random.default_rng(7)
B_LEN, N_BOOT = 4, 5000


def boot(a, b):
    d = (logs[a]["net"] - logs[b]["net"]).values
    n = len(d)
    nb = int(np.ceil(n / B_LEN))
    out = np.empty(N_BOOT)
    for k in range(N_BOOT):
        starts = rng.integers(0, n - B_LEN + 1, nb)
        samp = np.concatenate([d[s:s + B_LEN] for s in starts])[:n]
        out[k] = samp.mean() * ppy * 100
    return d.mean() * ppy * 100, np.percentile(out, [2.5, 97.5]), float((out > 0).mean())


print(f"\n=== PAIRED BLOCK BOOTSTRAP: annualised net-return difference vs {BASE} (pct-pts, block={B_LEN}) ===")
for k in (MINE, USER, "0.33/0.75", "0.40/0.66", "0.35/0.66", "0.30/0.66", "0.00/0.75", "0.45/0.75", "0.50/0.75"):
    m, (lo, hi), p = boot(k, BASE)
    print(f"  {k}  diff {m:+6.2f}   95% CI [{lo:+6.2f}, {hi:+6.2f}]   P(diff>0) {p:.2f}")

print("\n=== HOW OFTEN DO THE BANDS DISAGREE? (share of periods) ===")
for k in (MINE, USER):
    a, b = logs[BASE]["allow_new"], logs[k]["allow_new"]
    print(f"  {k}: base blocked & {k} allowed {100*((~a)&b).mean():.1f}%   "
          f"base allowed & {k} blocked {100*(a&(~b)).mean():.1f}%   "
          f"mean dynN base {logs[BASE]['dyn_n'].mean():.1f} vs {logs[k]['dyn_n'].mean():.1f}")

ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
out = os.path.join(HERE, f"run_regband_{args.tag}_step{STEP}_off{OFFSET}_hb{HOLD_BUF}_{args.fill}_{ts}")
os.makedirs(out, exist_ok=True)
summ.to_csv(os.path.join(out, "summary_grid.csv"))
yr.to_csv(os.path.join(out, "calendar_year_returns.csv"))
for k in keys:
    logs[k].to_csv(os.path.join(out, f"log_{k.replace('/', '_')}.csv"))
print("\nSaved to", out)
