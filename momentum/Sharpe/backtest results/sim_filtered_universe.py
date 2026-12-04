"""
SANDBOX - no live code touched.  Does applying the liquidity filters (MDTV, min CMP, min market cap)
to the NSEAll universe - and computing the regime score on that filtered universe - improve CAGR / drawdown?

Live pipeline today (momentum_lib.compute_universe_rankings):
  * Z-scores / COMPOSITE are computed over the WHOLE universe;
  * MDTV (12M or 6M median turnover >= 1 Cr) gates RANK eligibility only;
  * min CMP (50) and min market cap (1000 Cr) only block NEW entries;
  * the regime score is measured on the WHOLE universe (explicitly decoupled from the gates).
The earlier sims (sim_regime_band_nseall / sim_simple_regime) did not model the CMP / market-cap entry blocks.

Treatments (all use the live-faithful slot fill, hold buffer 90, 28d lock, REL_DD -20, friction 0.2%, biweekly):
  V0_legacy    : ranking + whole-universe regime exactly as in the earlier sims (no CMP / mcap entry blocks)
  V1_live_cfg  : V0 + CMP>=50 and mcap>=1000Cr as NEW-ENTRY blocks (what the live config actually does)
  V2_filt_regime: V1 ranking/entries, but the REGIME score is computed only over the filtered universe
                  F_t = priced & MDTV-eligible & CMP>=50 & mcap>=1000Cr  (point-in-time at each date)
  V3_filt_both : Z-scores, ranks AND regime all computed within F_t (a held name that leaves F_t has no
                  rank -> exits on the next rebalance)

Point-in-time proxies: MDTV from price*volume exactly as ml.compute_turnover; CMP = price at the date
(History prices, assumed split-adjusted -> understates old prices vs the unadjusted CMP the live filter sees);
market cap_t = price_t * (STOCKDB mcap_now / last History price)  i.e. CONSTANT share count (ignores issuance /
buybacks).  STOCKDB mcap 0 -> pass, missing -> fail (same as the live code).  EQ-series filter is not modelled.

usage: python sim_filtered_universe.py <History_updated_NSEAll.xlsx>
"""
import sys, os, pickle, datetime, warnings, io, contextlib
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SHARPE_ROOT = os.path.dirname(HERE)
sys.path.insert(0, SHARPE_ROOT)
import momentum_lib as ml
warnings.filterwarnings("ignore")

FILE = sys.argv[1]
STEP = 2
OLD_CACHE = os.path.join(HERE, ".cache_regnseall_nseall.pkl")
F_CACHE = os.path.join(HERE, ".cache_filtered_universe.pkl")
SHARPE_WINDOWS = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}
RFR_ANNUAL, TRADING_DAYS, FRICTION = 0.07, 252, 0.002
MIN_N, MAX_N, REL_DD, HOLD_BUF, MIN_HOLD = 5, 30, -20, 90, 28
MIN_TURN, MIN_CMP, MIN_MCAP = 1.0, 50.0, 1000.0
W = (0.35, 0.25, 0.25, 0.15)
CASH_P = (1.06 ** (STEP / 52)) - 1.0
ppy = 52 / STEP
rfr_daily = RFR_ANNUAL / TRADING_DAYS

prices_df, nifty_series, stock_tickers, dates = ml.load_prices(FILE)
volume_df = ml.load_volume(FILE).reindex(index=prices_df.index, columns=prices_df.columns)
tick = list(prices_df.index)
trow = {t: i for i, t in enumerate(tick)}
dt_idx = pd.DatetimeIndex(dates)
eow = [dates[i] for i in range(len(dt_idx) - 1) if dt_idx[i].isocalendar().week != dt_idx[i + 1].isocalendar().week]
eow.append(dates[-1])
valid_dates = [d for d in eow if dates.index(d) >= 252][::STEP]
P = prices_df.values
ncol = P.shape[1]
E50 = prices_df.T.ewm(span=50, adjust=False).mean().T.values
E200 = prices_df.T.ewm(span=200, adjust=False).mean().T.values
LVP = np.maximum.accumulate(np.where(~np.isnan(P), np.arange(ncol)[None, :], -1), axis=1)
PF = prices_df.ffill(axis=1).values
nifty_ff = nifty_series.ffill()
nf = nifty_ff.values

# ---- STOCKDB market cap -> constant share count proxy ----
sdb = pd.read_csv(os.path.join(SHARPE_ROOT, "STOCKDB.csv"))
mcap_raw = {str(a).strip(): float(b) for a, b in zip(sdb["SYMBOL"], sdb["MARKETCAP_CR"])}   # absolute Rs
last_px = pd.Series(PF[:, -1], index=tick)
shares_cr = np.full(len(tick), np.nan)       # market cap (Cr) per Re of price
mcap_pass_always = np.zeros(len(tick), bool)
mcap_missing = np.zeros(len(tick), bool)
for t, r in trow.items():
    raw = mcap_raw.get(t)
    if raw is None:
        mcap_missing[r] = True
    elif raw == 0:
        mcap_pass_always[r] = True
    elif pd.notna(last_px.iloc[r]) and last_px.iloc[r] > 0:
        shares_cr[r] = (raw / 1e7) / last_px.iloc[r]
print(f"tickers {len(tick)}: mcap missing {mcap_missing.sum()}, zero(pass) {mcap_pass_always.sum()}, "
      f"usable {np.isfinite(shares_cr).sum()}", flush=True)

# ---- point-in-time turnover (same semantics as ml.compute_turnover) ----
D = (P * volume_df.values) / 1e7
nz = [np.where(~np.isnan(D[r]))[0] for r in range(len(tick))]
vals = [D[r][nz[r]] for r in range(len(tick))]
def turn_at(idx):
    t12 = np.full(len(tick), np.nan); t6 = np.full(len(tick), np.nan)
    for r in range(len(tick)):
        k = np.searchsorted(nz[r], idx, side="right")
        if k < 20:
            continue
        v = vals[r][:k]
        t12[r] = np.median(v[-252:]) if min(k, 252) >= 10 else np.nan
        t6[r] = np.median(v[-126:]) if min(k, 126) >= 10 else np.nan
    return t12, t6

def masks_at(idx):
    """-> (priced, adtv_ok, entry_ok[cmp&mcap], F = priced&adtv&cmp&mcap) as boolean arrays over tick"""
    t12, t6 = turn_at(idx)
    priced = LVP[:, idx] >= idx - 5
    adtv = np.nan_to_num(t12, nan=-1) >= MIN_TURN
    adtv |= np.nan_to_num(t6, nan=-1) >= MIN_TURN
    px = PF[:, idx]
    cmp_ok = np.nan_to_num(px, nan=0) >= MIN_CMP
    mcap_t = px * shares_cr
    mcap_ok = mcap_pass_always | (np.nan_to_num(mcap_t, nan=0) >= MIN_MCAP)
    entry_ok = cmp_ok & mcap_ok
    return priced, adtv, entry_ok, priced & adtv & entry_ok

def regime_parts(rows, idx, pct, comp):
    """Whole-set regime signals over the ticker rows `rows` (same definition as ml.compute_regime_score)."""
    lv = LVP[rows, idx]; ok = lv >= 0
    r_, c_ = rows[ok], lv[ok]
    ema50 = float((P[r_, c_] > E50[r_, c_]).sum()) / max(1, ok.sum())
    trend = float((E50[r_, c_] > E200[r_, c_]).sum()) / max(1, ok.sum())
    m52 = (pct.values >= -25)
    breadth = float(m52.sum()) / max(1, len(rows))
    mom = float((comp.values[m52] > 1.5).sum()) / max(1, int(m52.sum()))
    return ema50, trend, breadth, mom

def lean_filtered(idx, mem_rows):
    mem = [tick[i] for i in mem_rows]
    sl = prices_df.loc[mem].iloc[:, :idx + 1]
    with contextlib.redirect_stdout(io.StringIO()):
        _, z = ml.compute_sharpe(sl, mem, SHARPE_WINDOWS, rfr_daily, TRADING_DAYS)
        pct = ml.compute_pct_from_52h(sl, mem)
    comp = z["COMPOSITE"].map(ml.normalise_composite)
    rdd = ml.compute_relative_52h_dd(pct, nifty_series.iloc[:idx + 1], eligible_mask=pct >= -25)
    elig = pct >= -25                                   # MDTV/CMP/mcap already enforced by membership
    rank = comp[elig].rank(ascending=False, method="first", na_option="bottom").sort_values()
    e50, tr, br, mo = regime_parts(mem_rows, idx, pct, comp)
    res = pd.DataFrame({"RANK": rank, "COMPOSITE": comp, "PCT_FROM_52H": pct, "REL_52H_DD": rdd})
    return {"res": res, "ema50": e50, "trend": tr, "breadth": br, "mom": mo, "n": len(mem)}

# ---- phase 1: per-date masks, V2 regime parts, V3 filtered-universe rankings ----
old = pickle.load(open(OLD_CACHE, "rb"))
fc = pickle.load(open(F_CACHE, "rb")) if os.path.exists(F_CACHE) else {}
t0 = datetime.datetime.now()
for i, d in enumerate(valid_dates[:-1]):
    if d in fc:
        continue
    idx = dates.index(d)
    priced, adtv, entry_ok, F = masks_at(idx)
    rows = np.where(F)[0]
    o = old[d]["res"].reindex(tick)
    v2 = regime_parts(rows, idx, o["PCT_FROM_52H"].iloc[rows], o["COMPOSITE"].iloc[rows])
    v3 = lean_filtered(idx, rows)
    fc[d] = {"entry_ok": entry_ok, "F": F, "n_F": int(F.sum()), "n_all": int(priced.sum()),
             "v2": v2, "v3": v3}
    if (i + 1) % 10 == 0:
        pickle.dump(fc, open(F_CACHE + ".tmp", "wb")); os.replace(F_CACHE + ".tmp", F_CACHE)
    sys.stdout.write(f"\r  prep [{i+1}/{len(valid_dates)-1}] {d} elapsed {(datetime.datetime.now()-t0).total_seconds():6.0f}s")
    sys.stdout.flush()
pickle.dump(fc, open(F_CACHE + ".tmp", "wb")); os.replace(F_CACHE + ".tmp", F_CACHE)
print("\nphase 1 done", flush=True)

# ---- phase 2: engine ----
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

TREATS = ["V0_legacy", "V1_live_cfg", "V2_filt_regime", "V3_filt_both"]
RULES = {                       # name -> (gate, full, fixedN or None)
    "live_score(.40/.75,dynN)": (0.40, 0.75, None),
    "gate.35_N30": (0.35, None, 30),
    "gate.40_N30": (0.40, None, 30),
    "gate.45_N30": (0.45, None, 30),
    "gate.50_N30": (0.50, None, 30),
    "no_regime_N30": (0.00, None, 30),
}

def get_inputs(treat, d):
    o, f = old[d], fc[d]
    if treat == "V3_filt_both":
        v = f["v3"]; return v["res"], (v["ema50"], v["trend"], v["breadth"], v["mom"]), None
    if treat == "V2_filt_regime":
        return o["res"], f["v2"], f["entry_ok"]
    if treat == "V1_live_cfg":
        return o["res"], (o["ema50"], o["trend"], o["breadth"], o["mom"][1.5]), f["entry_ok"]
    return o["res"], (o["ema50"], o["trend"], o["breadth"], o["mom"][1.5]), None

st = {(t, r): {"port": {}, "eq": 2e6, "log": []} for t in TREATS for r in RULES}
for i in range(len(valid_dates) - 1):
    t_date, n_date = valid_dates[i], valid_dates[i + 1]
    idx, nidx = dates.index(t_date), dates.index(n_date)
    nifty_ret = nf[nidx] / nf[idx] - 1.0
    for treat in TREATS:
        res, comps, entry_ok = get_inputs(treat, t_date)
        score = W[0] * comps[0] + W[1] * comps[1] + W[2] * comps[2] + W[3] * comps[3]
        rank_s, comp_s, pct_s, rdd_s = res["RANK"], res["COMPOSITE"], res["PCT_FROM_52H"], res["REL_52H_DD"]
        ranked_all = rank_s.dropna().sort_values().index.tolist()
        if entry_ok is not None:
            ranked = [t for t in ranked_all if entry_ok[trow[t]]]       # entry blocks (held names unaffected)
        else:
            ranked = ranked_all
        for rname, (gate, full, fixN) in RULES.items():
            s = st[(treat, rname)]
            allow = score >= gate
            N = fixN if fixN else int(MIN_N + min(score / full, 1.0) * (MAX_N - MIN_N))
            cur, nxt = s["port"], []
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
                slots = N - len(nxt)
                for t in ranked:
                    if slots <= 0:
                        break
                    if t not in hs:
                        nxt.append(t); slots -= 1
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
            s["log"].append({"date": pd.Timestamp(t_date), "score": score, "allow": allow, "held": len(actual), "eq_w": ew,
                             "turnover": chg / 2 * 100, "net": net, "nifty": nifty_ret, "equity": s["eq"],
                             "n_univ": fc[t_date]["n_F"] if treat in ("V2_filt_regime", "V3_filt_both") else fc[t_date]["n_all"]})
            s["port"] = actual
    sys.stdout.write(f"\r  sim [{i+1}/{len(valid_dates)-1}] {t_date}"); sys.stdout.flush()
print()

years = (valid_dates[-1] - valid_dates[0]).days / 365.25
L = {k: pd.DataFrame(s["log"]).set_index("date") for k, s in st.items()}

def met(df):
    eq = df["equity"]
    cagr = ((eq.iloc[-1] / 2e6) ** (1 / years) - 1) * 100
    mdd = ((eq / eq.cummax()) - 1).min() * 100
    sh = (df["net"].mean() - CASH_P) / df["net"].std(ddof=1) * np.sqrt(ppy)
    return dict(CAGR=cagr, MDD=mdd, Sharpe=sh, Calmar=cagr / abs(mdd), open_pct=100 * df["allow"].mean(),
                score=df["score"].mean(), held=df["held"].mean(), exposure=100 * df["eq_w"].mean(),
                turnover=df["turnover"].mean(), univ=df["n_univ"].mean())

print(f"\nperiods {len(valid_dates)-1}  {valid_dates[0]} .. {valid_dates[-1]}")
for rname in RULES:
    t = pd.DataFrame({tr: met(L[(tr, rname)]) for tr in TREATS}).T
    print(f"\n=== rule: {rname} ===")
    print(t.to_string(float_format=lambda x: f"{x:.2f}"))

rng = np.random.default_rng(9)
def boot(a, b, Lb=4, N=10000):
    la, lb = np.log1p(a.values), np.log1p(b.values); n = len(la); nb = int(np.ceil(n / Lb)); out = np.empty(N)
    for k in range(N):
        s_ = rng.integers(0, n - Lb + 1, nb); ix = np.concatenate([np.arange(j, j + Lb) for j in s_])[:n]
        out[k] = (np.exp(la[ix].mean() * ppy) - np.exp(lb[ix].mean() * ppy)) * 100
    return (np.exp(la.mean() * ppy) - np.exp(lb.mean() * ppy)) * 100, np.percentile(out, [2.5, 97.5]), (out > 0).mean()

print("\n=== paired block bootstrap: CAGR diff (pct-pts), block=4 periods ===")
print("-- vs V0_legacy, same rule")
for rname in ("live_score(.40/.75,dynN)", "gate.40_N30"):
    for tr in TREATS[1:]:
        pt, ci, p = boot(L[(tr, rname)]["net"], L[("V0_legacy", rname)]["net"])
        print(f"  {rname:26s} {tr:15s} {pt:+6.2f}  [{ci[0]:+6.2f},{ci[1]:+6.2f}]  P(>0) {p:.2f}")
print("-- vs V1_live_cfg (the actual live config), same rule")
for rname in ("live_score(.40/.75,dynN)", "gate.40_N30"):
    for tr in TREATS[2:]:
        pt, ci, p = boot(L[(tr, rname)]["net"], L[("V1_live_cfg", rname)]["net"])
        print(f"  {rname:26s} {tr:15s} {pt:+6.2f}  [{ci[0]:+6.2f},{ci[1]:+6.2f}]  P(>0) {p:.2f}")

print("\n=== calendar-year returns (%), live_score rule ===")
yr = pd.DataFrame({tr: L[(tr, "live_score(.40/.75,dynN)")]["net"].groupby(L[(tr, "live_score(.40/.75,dynN)")].index.year)
                   .apply(lambda x: ((1 + x).prod() - 1) * 100) for tr in TREATS})
yr["NIFTY500"] = L[("V0_legacy", "live_score(.40/.75,dynN)")]["nifty"].groupby(
    L[("V0_legacy", "live_score(.40/.75,dynN)")].index.year).apply(lambda x: ((1 + x).prod() - 1) * 100)
print(yr.to_string(float_format=lambda x: f"{x:.1f}"))

print("\n=== universe size (avg names): all priced vs filtered F_t ===")
nn = pd.DataFrame({"all_priced": [fc[d]["n_all"] for d in valid_dates[:-1]], "filtered": [fc[d]["n_F"] for d in valid_dates[:-1]]},
                  index=pd.to_datetime([str(d) for d in valid_dates[:-1]]))
print(nn.groupby(nn.index.year).mean().round(0).to_string())

ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
out = os.path.join(HERE, f"run_filtered_universe_{ts}")
os.makedirs(out, exist_ok=True)
for (tr, rn), df in L.items():
    df.to_csv(os.path.join(out, f"log_{tr}_{rn.split('(')[0].replace('.', '')}.csv"))
print("\nSaved to", out)
