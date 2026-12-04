"""
SANDBOX - no live code touched.  Simple benchmark-trend regime filters vs the live 4-signal regime score.

Same live-faithful engine and cached rankings as sim_universe_compare.py / sim_regime_nseall_live.py
(hold buffer 90, 28d lock, EXIT_52H / EXIT_FILTER / EXIT_REL_DD -20 / EXIT_RANK, MDTV>=1.0 Cr via cached
ranks, friction 0.2%, cap 1/30 per name, cash 6% p.a., biweekly).  Only the regime rule differs:

  live_score      : score>=0.40 gates new buys, dynamic N 5..30 (the current system)
  gate_only_N30   : the same 0.40 score gate, but fixed N=30 (isolates dynamic N)
  no_regime_N30   : never block, N=30
  ema50_hold_N30  : NIFTY500 close > its 50d EMA allows new buys, else no new buys (exits still run), N=30
  ema50_hold_N20  : same, N=20
  ema50_cash_N30  : below the EMA50 -> sell EVERYTHING and sit in cash; above -> rebuy top 30
  ema200_hold_N30 / ema200_cash_N30 : same with the 200d EMA
  trend_hold_N30  : NIFTY>EMA50 AND EMA50>EMA200
Universes: nseall, n750_cur, n1000_cur (current-member lists applied backwards -> hindsight-biased upward;
see sim_universe_compare.py).  Regime filters are computed from the NIFTY500 series only (no look-ahead).

usage: python sim_simple_regime.py <History_updated_NSEAll.xlsx>
"""
import sys, os, pickle, datetime, warnings
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import momentum_lib as ml
warnings.filterwarnings("ignore")

FILE = sys.argv[1]
STEP = 2
OLD_CACHE = os.path.join(HERE, ".cache_regnseall_nseall.pkl")
UNI_CACHE = os.path.join(HERE, ".cache_universe_compare.pkl")
FRICTION, MAX_N, MIN_N, REL_DD, HOLD_BUF, MIN_HOLD = 0.002, 30, 5, -20, 90, 28
W = (0.35, 0.25, 0.25, 0.15)
CASH_P = (1.06 ** (STEP / 52)) - 1.0
ppy = 52 / STEP

prices_df, nifty_series, stock_tickers, dates = ml.load_prices(FILE)
dt_idx = pd.DatetimeIndex(dates)
eow = [dates[i] for i in range(len(dt_idx) - 1) if dt_idx[i].isocalendar().week != dt_idx[i + 1].isocalendar().week]
eow.append(dates[-1])
valid_dates = [d for d in eow if dates.index(d) >= 252][::STEP]
PF = prices_df.ffill(axis=1).values
trow = {t: i for i, t in enumerate(prices_df.index)}
nifty_ff = nifty_series.ffill()
nf500 = nifty_ff.values                       # NIFTY500: used for the "nifty" comparison column only
FILL = os.environ.get("FILL", "slots")      # slots = live-faithful (default) | topn = legacy sim rule
BENCH = os.environ.get("BENCH", "nifty500")   # regime-filter benchmark: nifty500 (default) | niftybees (NIFTY50 ETF proxy)
if BENCH == "niftybees":
    _b = pd.read_csv(os.environ["BENCH_CSV"], index_col=0, parse_dates=True)["close"]
    bench_ff = _b.reindex(pd.DatetimeIndex(dates)).ffill().bfill()
else:
    bench_ff = nifty_ff.copy(); bench_ff.index = pd.DatetimeIndex(dates)
e50 = bench_ff.ewm(span=50, adjust=False).mean().values
e200 = bench_ff.ewm(span=200, adjust=False).mean().values
nf = bench_ff.values
print("regime benchmark:", BENCH, " entry fill:", FILL)

old = pickle.load(open(OLD_CACHE, "rb"))
ucache = pickle.load(open(UNI_CACHE, "rb"))


def get_data(u, d):
    return old[d] if u == "nseall" else ucache[(u, d)]


def regime(var, c, idx):
    """-> (allow_new, N, cash_mode_liquidate)"""
    score = W[0] * c["ema50"] + W[1] * c["trend"] + W[2] * c["breadth"] + W[3] * c["mom"][1.5]
    above50, above200 = nf[idx] > e50[idx], nf[idx] > e200[idx]
    if var.startswith("no_regime_N") and var != "no_regime_N30":      # no_regime_N15 / N20 / N25 ...
        return True, int(var.rsplit("N", 1)[1]), False
    if var == "live_score":
        return score >= 0.40, int(MIN_N + min(score / 0.75, 1.0) * (MAX_N - MIN_N)), False
    if var == "gate_only_N30":
        return score >= 0.40, 30, False
    if var == "no_regime_N30":
        return True, 30, False
    if var == "ema50_hold_N30":
        return above50, 30, False
    if var == "ema50_hold_N20":
        return above50, 20, False
    if var == "ema50_cash_N30":
        return above50, 30, True
    if var == "ema200_hold_N30":
        return above200, 30, False
    if var == "ema200_cash_N30":
        return above200, 30, True
    if var == "trend_hold_N30":
        return (above50 and (e50[idx] > e200[idx])), 30, False
    raise KeyError(var)


VARS = ["live_score", "gate_only_N30", "no_regime_N30", "ema50_hold_N30", "ema50_hold_N20",
        "ema50_cash_N30", "ema200_hold_N30", "ema200_cash_N30", "trend_hold_N30",
        "no_regime_N15", "no_regime_N20", "no_regime_N25"]
UNIS = ["nseall", "n750_cur", "n1000_cur"]

vol_cache = {}
def get_vol(tk, idx):
    key = (tk, idx)
    if key in vol_cache:
        return vol_cache[key]
    px = prices_df.loc[tk].iloc[:idx + 1].dropna()
    out = None
    if len(px) > 10:
        vs = []
        for w in (252, 189, 126, 63):
            pw = px.iloc[-w:] if len(px) >= w else px
            lr = np.diff(np.log(pw.values))
            if len(lr) > 5:
                vs.append(np.std(lr, ddof=1) * np.sqrt(252))
        if vs and np.mean(vs) > 0:
            out = float(np.mean(vs))
    vol_cache[key] = out
    return out


st = {(u, v): {"port": {}, "eq": 2e6, "log": []} for u in UNIS for v in VARS}
nifty_eq = 2e6
for i in range(len(valid_dates) - 1):
    t_date, n_date = valid_dates[i], valid_dates[i + 1]
    idx, nidx = dates.index(t_date), dates.index(n_date)
    nifty_ret = nf500[nidx] / nf500[idx] - 1.0
    for (u, v), s in st.items():
        c = get_data(u, t_date)
        res = c["res"]
        rank_s, comp_s, pct_s, rdd_s = res["RANK"], res["COMPOSITE"], res["PCT_FROM_52H"], res["REL_52H_DD"]
        ranked = rank_s.dropna().sort_values().index.tolist()
        allow, N, liquidate = regime(v, c, idx)
        cur, nxt = s["port"], []
        if liquidate and not allow:
            nxt = []
        else:
            for tk, p in cur.items():
                held = (t_date - p["entry_date"]).days
                rk, p52, rd = rank_s.get(tk, np.nan), pct_s.get(tk, np.nan), rdd_s.get(tk, np.nan)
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
            if allow:
                hs = set(nxt)
                if FILL == "slots":      # live Sharpe.py: fill only the open slots (N - held), walking past rank N if needed
                    slots = N - len(nxt)
                    for t in ranked:
                        if slots <= 0:
                            break
                        if t not in hs:
                            nxt.append(t); slots -= 1
                else:                    # legacy sim rule: add every top-N name not already held (holdings can exceed N)
                    nxt.extend([t for t in ranked[:N] if t not in hs])
        raw = {}
        for tk in nxt:
            cs = comp_s.get(tk, 0.0)
            cs = 0.0 if pd.isna(cs) else cs
            mv = get_vol(tk, idx)
            raw[tk] = cs / mv if mv else cs
        tot = sum(raw.values())
        actual = {}
        for tk in nxt:
            nw = raw[tk] / tot if tot > 0 else 1.0 / len(nxt)
            actual[tk] = {"entry_date": cur[tk]["entry_date"] if tk in cur else t_date, "weight": min(1.0 / MAX_N, nw)}
        if actual:
            r2 = np.array([trow[t] for t in actual]); wts = np.array([actual[t]["weight"] for t in actual])
            gross = float(np.nansum((PF[r2, nidx] / PF[r2, idx] - 1.0) * wts)) + max(0.0, 1 - wts.sum()) * CASH_P
            ew = float(wts.sum())
        else:
            gross, ew = CASH_P, 0.0
        if pd.isna(gross):
            gross = 0.0
        chg = sum(abs((actual[t]["weight"] if t in actual else 0.0) - (cur[t]["weight"] if t in cur else 0.0))
                  for t in set(cur) | set(actual))
        net = gross - chg * FRICTION
        s["eq"] *= 1 + net
        s["log"].append({"date": pd.Timestamp(t_date), "allow": allow, "held": len(actual), "eq_w": ew,
                         "turnover": chg / 2 * 100, "net": net, "nifty": nifty_ret, "equity": s["eq"]})
        s["port"] = actual
    sys.stdout.write(f"\r  sim [{i+1}/{len(valid_dates)-1}] {t_date}"); sys.stdout.flush()
print()

years = (valid_dates[-1] - valid_dates[0]).days / 365.25
L = {k: pd.DataFrame(s["log"]).set_index("date") for k, s in st.items()}
nifty_cagr = ((1 + L[("nseall", "live_score")]["nifty"]).prod() ** (1 / years) - 1) * 100


def met(df):
    eq = df["equity"]
    cagr = ((eq.iloc[-1] / 2e6) ** (1 / years) - 1) * 100
    mdd = ((eq / eq.cummax()) - 1).min() * 100
    sh = (df["net"].mean() - CASH_P) / df["net"].std(ddof=1) * np.sqrt(ppy)
    flips = (df["allow"].astype(int).diff().abs() == 1).sum() / years
    return dict(CAGR=cagr, MDD=mdd, Sharpe=sh, Calmar=cagr / abs(mdd), open_pct=100 * df["allow"].mean(),
                flips_pa=flips, held=df["held"].mean(), exposure=100 * df["eq_w"].mean(), turnover=df["turnover"].mean())


print(f"\nperiods {len(valid_dates)-1}  {valid_dates[0]} .. {valid_dates[-1]}  NIFTY500 CAGR {nifty_cagr:.1f}%")
summ = {}
for u in UNIS:
    t = pd.DataFrame({v: met(L[(u, v)]) for v in VARS}).T
    summ[u] = t
    print(f"\n=== {u} (hold buffer 90, biweekly) ===")
    print(t.to_string(float_format=lambda x: f"{x:.2f}"))

rng = np.random.default_rng(3)
def boot(a, b, Lb=4, N=10000):
    la, lb = np.log1p(a.values), np.log1p(b.values); n = len(la); nb = int(np.ceil(n / Lb)); out = np.empty(N)
    for k in range(N):
        s_ = rng.integers(0, n - Lb + 1, nb); ix = np.concatenate([np.arange(j, j + Lb) for j in s_])[:n]
        out[k] = (np.exp(la[ix].mean() * ppy) - np.exp(lb[ix].mean() * ppy)) * 100
    return (np.exp(la.mean() * ppy) - np.exp(lb.mean() * ppy)) * 100, np.percentile(out, [2.5, 97.5]), (out > 0).mean()

print("\n=== paired block bootstrap vs live_score: CAGR diff (pct-pts), block=4 periods ===")
for v in VARS[1:]:
    for u in UNIS:
        pt, ci, p = boot(L[(u, v)]["net"], L[(u, "live_score")]["net"])
        print(f"  {v:16s} {u:9s} {pt:+6.2f}  [{ci[0]:+6.2f},{ci[1]:+6.2f}]  P(>0) {p:.2f}")

print("\n=== calendar-year returns (%), nseall ===")
yr = pd.DataFrame({v: L[("nseall", v)]["net"].groupby(L[("nseall", v)].index.year).apply(lambda x: ((1 + x).prod() - 1) * 100)
                   for v in ["live_score", "no_regime_N30", "ema50_hold_N30", "ema50_cash_N30", "ema200_cash_N30"]})
yr["NIFTY500"] = L[("nseall", "live_score")]["nifty"].groupby(L[("nseall", "live_score")].index.year).apply(lambda x: ((1 + x).prod() - 1) * 100)
print(yr.to_string(float_format=lambda x: f"{x:.1f}"))

ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
out = os.path.join(HERE, f"run_simple_regime_{BENCH}_{FILL}_{ts}")
os.makedirs(out, exist_ok=True)
for u in UNIS:
    summ[u].to_csv(os.path.join(out, f"summary_{u}.csv"))
    for v in VARS:
        L[(u, v)].to_csv(os.path.join(out, f"log_{u}_{v}.csv"))
print("\nSaved to", out)
