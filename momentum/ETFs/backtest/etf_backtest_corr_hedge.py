"""
ETF Backtest -- LONG MOMENTUM + CORRELATION-GATED SHORT HEDGE on NSE ETFs
=====================================================================================
EVALUATION ONLY. Nothing here is wired into etf_momentum_ranking.py or the rotation sleeve.

Adapted from Pauchlyova & Vojtko, "Refining ETF Asset Momentum Strategy" (SSRN 5095447).

Monthly, signal at the month-end close, executed at the next day's close:
  score  = mean of the 3/6/9/12-month returns (assumption: the paper does not say whether
           returns, ranks or four portfolios are averaged; rank-average is a sensitivity)
  long   = top 4, 25% each, no filter
  signal = mean pairwise correlation of daily returns, 20 days > 250 days (assumed definition)

  A  long only
  B  paper:  A + 30% short of the lowest-ranked ETF while the signal is on (theoretical here)
  C  proxy:  A + 30% short NIFTYBEES while the signal is on (stand-in for index futures)
  D  no short: long book cut to 70% while the signal is on

Universe: the 7 long-history ETFs (the paper's 13 assets cannot be matched). The extended
run adds GILT5YBEES and SILVERBEES, each once it has 12 months of history.

Shorts are settled daily against cash (futures-like): no interest is credited on short
proceeds, and basis / borrow cost is 0 unless stated. Idle (or negative) cash earns 5.5%.
Costs: Rs20/leg; a 20 bps one-way ladder is reported beside it. Taxes are not modelled.

Usage:  python etf_backtest_corr_hedge.py
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

_BT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_BT_DIR))

import etf_backtest_current_vs_nifty500 as bt                            # noqa: E402
from etf_backtest_current_vs_nifty500_clean import detect_and_clean       # noqa: E402
from etf_backtest_dual_momentum import gem_schedule, simulate_weights, month_end_signal_idx  # noqa: E402

START = bt.START_CAPITAL
FEE = bt.TRADE_COST_FIXED
CASH_PA = 0.055
COMMON_START = pd.Timestamp("2017-10-02")
LOOKBACKS = [63, 126, 189, 252]
HEDGE = "NIFTYBEES"

CORE = ["NIFTYBEES", "JUNIORBEES", "BANKBEES", "MOM100", "CPSEETF", "HNGSNGBEES", "GOLDBEES"]
EXTENDED = CORE + ["GILT5YBEES", "SILVERBEES"]


# ------------------------------------------------------------------ signals
def mean_pairwise_corr(r: np.ndarray) -> float:
    with np.errstate(invalid="ignore", divide="ignore"):
        c = np.corrcoef(r, rowvar=False)
    return float(np.nanmean(c[np.triu_indices_from(c, k=1)]))


def monthly_signals(prices, uni, score_mode="ret", corr_s=20, corr_l=250):
    """One record per month-end: eligible ETFs ranked best-first, and the correlation state."""
    px = prices[uni].values
    rets = prices[uni].pct_change(fill_method=None).values
    maxlb = max(LOOKBACKS)
    out = []
    for s in month_end_signal_idx(prices.index):
        if s + 1 < bt.MIN_HISTORY_DAYS or s < max(maxlb, corr_l):
            continue
        elig = np.where(~np.isnan(px[s - maxlb: s + 1]).any(axis=0))[0]
        by_lb = np.array([px[s, elig] / px[s - lb, elig] - 1.0 for lb in LOOKBACKS])
        if score_mode == "rank":
            score = by_lb.argsort(axis=1).argsort(axis=1).mean(axis=0) + 1e-6 * by_lb.mean(axis=0)
        else:
            score = by_lb.mean(axis=0)
        order = elig[np.argsort(-score)]
        c_s = mean_pairwise_corr(rets[s - corr_s + 1: s + 1][:, elig])
        c_l = mean_pairwise_corr(rets[s - corr_l + 1: s + 1][:, elig])
        out.append({"s": s, "e": s + 1, "order": order, "c_s": c_s, "c_l": c_l, "on": c_s > c_l})
    return out


def build_schedule(sigs, uni, n_long=4, hedge=None, w=0.30, gate="on"):
    """exec row index -> (long weights, short weights). hedge: None | worst | nifty | derisk.
    gate: on (C_short > C_long) | off (the inverse) | always."""
    sched = {}
    for g in sigs:
        wl, ws = np.zeros(len(uni)), np.zeros(len(uni))
        wl[g["order"][:n_long]] = 1.0 / n_long
        active = {"on": g["on"], "off": not g["on"], "always": True}[gate]
        if hedge and active:
            if hedge == "worst":
                ws[g["order"][-1]] = w
            elif hedge == "nifty":
                ws[uni.index(HEDGE)] = w
            elif hedge == "derisk":
                wl *= 1.0 - w
        sched[g["e"]] = (wl, ws)
    return sched


# ------------------------------------------------------------------ engine
def simulate(prices, uni, sched, cash_pa=CASH_PA, bps=0.0, short_carry_pa=0.0):
    rets = prices[uni].pct_change(fill_method=None).fillna(0.0).values
    T, N = rets.shape
    lng, sht = np.zeros(N), np.zeros(N)
    cash = START
    eq = np.empty(T)
    turn = 0.0
    for i in range(T):
        short_pnl = -(sht * rets[i]).sum()
        lng *= 1.0 + rets[i]
        sht *= 1.0 + rets[i]
        cash += short_pnl
        cash *= 1.0 + cash_pa / 365.0
        cash += sht.sum() * short_carry_pa / 252.0
        if i in sched:
            wl, ws = sched[i]
            equity = lng.sum() + cash
            dl, ds = wl * equity - lng, ws * equity - sht
            notional = np.abs(dl).sum() + np.abs(ds).sum()
            legs = int((np.abs(dl) > 1.0).sum() + (np.abs(ds) > 1.0).sum())
            cost = notional * bps / 1e4 + legs * FEE
            scale = (equity - cost) / equity
            lng, sht = wl * equity * scale, ws * equity * scale
            cash = equity * scale - lng.sum()
            turn += notional / equity
        eq[i] = lng.sum() + cash
    return pd.Series(eq, index=prices.index), turn


# ------------------------------------------------------------------ reporting
def rebase(s):
    s = s[s.index >= COMMON_START]
    return s / s.iloc[0] * START


def stats(eq):
    m = bt.compute_metrics(eq)
    return {"CAGR%": m["cagr"] * 100, "Vol%": m["vol"] * 100, "MaxDD%": m["max_dd"] * 100,
            "CAGR/vol": m["sharpe"], "Calmar": m["cagr"] / abs(m["max_dd"])}


def cagr_ex_year(eq, year):
    r = eq.pct_change().dropna()
    r = r[r.index.year != year]
    return ((1 + r).prod() ** (252.0 / len(r)) - 1) * 100


def bootstrap_diff(a, b, block=6, n=5000, seed=7):
    """Paired block bootstrap of monthly returns: (a - b) in annual return and return/vol."""
    m = pd.concat([a, b], axis=1).resample("ME").last().pct_change().dropna().values
    rng = np.random.default_rng(seed)
    T = len(m)
    d_ret, d_sh = np.empty(n), np.empty(n)
    for k in range(n):
        starts = rng.integers(0, T, size=T // block + 1)
        idx = np.concatenate([(np.arange(block) + s) % T for s in starts])[:T]
        x = m[idx]
        ann = np.prod(1 + x, axis=0) ** (12.0 / T) - 1
        vol = x.std(axis=0, ddof=1) * np.sqrt(12)
        d_ret[k] = ann[0] - ann[1]
        d_sh[k] = ann[0] / vol[0] - ann[1] / vol[1]
    return {"dCAGR 95%": (np.percentile(d_ret, 2.5) * 100, np.percentile(d_ret, 97.5) * 100),
            "dRet/vol 95%": (np.percentile(d_sh, 2.5), np.percentile(d_sh, 97.5)),
            "P(ret/vol better)": float((d_sh > 0).mean())}


def signal_test(prices, uni, sigs):
    """Next holding-period return of each leg, split by correlation state."""
    px = prices[uni].ffill().values
    rows = []
    for g, nxt in zip(sigs[:-1], sigs[1:]):
        if prices.index[g["e"]] < COMMON_START:
            continue
        fwd = px[nxt["e"]] / px[g["e"]] - 1.0
        rows.append({"on": g["on"], "top 4": np.nanmean(fwd[g["order"][:4]]),
                     "worst ETF": fwd[g["order"][-1]], "NIFTYBEES": fwd[uni.index(HEDGE)]})
    t = pd.DataFrame(rows)
    out = []
    for col in ["top 4", "worst ETF", "NIFTYBEES"]:
        on, off = t.loc[t["on"], col], t.loc[~t["on"], col]
        tstat = (on.mean() - off.mean()) / np.sqrt(on.var() / len(on) + off.var() / len(off))
        out.append({"leg": col, "on: mean%": on.mean() * 100, "on: months": len(on),
                    "off: mean%": off.mean() * 100, "off: months": len(off), "t(on-off)": tstat})
    return pd.DataFrame(out).set_index("leg")


def section(title):
    print("\n" + "=" * 100 + f"\n{title}\n" + "=" * 100)


def main():
    pd.set_option("display.width", 200)
    pd.set_option("display.max_columns", 20)
    fmt = lambda x: f"{x:,.2f}"

    meta, raw = bt.load_history_etfs(bt.HISTORY_FILE)
    prices, _ = detect_and_clean(raw)
    bench = pd.read_csv(_BT_DIR / "benchmark_equity_clean.csv", index_col=0, parse_dates=True).iloc[:, 0]
    live = pd.read_csv(_BT_DIR / "live_score_vs_sharpe_only_blend_live_equity.csv",
                       index_col=0, parse_dates=True)["equity"]
    print(f"[window] {COMMON_START.date()} -> {prices.index[-1].date()}")

    sigs = monthly_signals(prices, CORE)
    sigs_x = monthly_signals(prices, EXTENDED)
    in_win = [g for g in sigs if prices.index[g["e"]] >= COMMON_START]
    on_share = np.mean([g["on"] for g in in_win])
    print(f"[signal] months {len(in_win)}, correlation signal on in {on_share:.0%}")

    # regression check: with no short leg this engine must equal the dual-momentum engine
    a_sched = build_schedule(sigs, CORE)
    ref, _ = simulate_weights(prices, CORE, {k: v[0] for k, v in a_sched.items()}, CASH_PA, bps=20)
    own, _ = simulate(prices, CORE, a_sched, bps=20)
    print(f"[regression] long-only engine vs simulate_weights: max relative gap {np.abs(own / ref - 1).max():.2e}")

    variants = {
        "A  long only (top 4)":              (CORE, sigs, dict()),
        "B  + 30% short worst ETF (paper)":  (CORE, sigs, dict(hedge="worst")),
        "C  + 30% short Nifty (proxy)":      (CORE, sigs, dict(hedge="nifty")),
        "D  long cut to 70% when on":        (CORE, sigs, dict(hedge="derisk")),
        "Ax long only, extended universe":   (EXTENDED, sigs_x, dict()),
        "Bx paper, extended universe":       (EXTENDED, sigs_x, dict(hedge="worst")),
        "Cx Nifty proxy, extended universe": (EXTENDED, sigs_x, dict(hedge="nifty")),
        "Dx cut to 70%, extended universe":  (EXTENDED, sigs_x, dict(hedge="derisk")),
    }
    curves, curves20, turn = {}, {}, {}
    yrs = (prices.index[-1] - COMMON_START).days / 365.25
    for name, (uni, sg, kw) in variants.items():
        sched = build_schedule(sg, uni, **kw)
        eq, t = simulate(prices, uni, sched)
        curves[name], turn[name] = rebase(eq), t / yrs
        curves20[name] = rebase(simulate(prices, uni, sched, bps=20)[0])

    ew = {g["e"]: np.where(np.arange(len(CORE)) >= 0, 1.0 / len(CORE), 0) for g in sigs}
    sleeve = gem_schedule(prices, CORE, [252], 3, True, CASH_PA)
    for name, sched in [("Equal weight, 7 ETFs", ew), ("Rotation sleeve (top3 12M abs)", sleeve)]:
        curves[name] = rebase(simulate_weights(prices, CORE, sched, CASH_PA, 0)[0])
        curves20[name] = rebase(simulate_weights(prices, CORE, sched, CASH_PA, 20)[0])
    curves["Live ETF strategy (blend)"] = rebase(live)
    curves["Nifty 500 buy&hold"] = rebase(bench)

    section("HEADLINE  (Rs20/leg; cash 5.5%, live strategy as published with 2% cash)")
    rows = []
    for name, eq in curves.items():
        d = stats(eq)
        if name in curves20:
            s20 = stats(curves20[name])
            d["CAGR% @20bps"], d["MaxDD% @20bps"] = s20["CAGR%"], s20["MaxDD%"]
        d["CAGR% ex-2025"] = cagr_ex_year(eq, 2025)
        if name in turn:
            d["Turnover/yr"] = turn[name]
        rows.append(pd.Series(d, name=name))
    head = pd.DataFrame(rows)
    print(head.to_string(float_format=fmt, na_rep="-"))
    head.to_csv(_BT_DIR / "corr_hedge_headline.csv")

    section("SUB-PERIODS  (CAGR% / MaxDD% / CAGR-vol)")
    for label, lo, hi in [("2017-10 -> 2022-03", COMMON_START, "2022-03-31"),
                          ("2022-04 -> 2026-09", "2022-04-01", prices.index[-1])]:
        print(f"\n  {label}")
        for name in list(variants)[:4] + ["Equal weight, 7 ETFs"]:
            s = stats(curves[name].loc[lo:hi])
            print(f"    {name:<36} {s['CAGR%']:6.2f} / {s['MaxDD%']:7.2f} / {s['CAGR/vol']:5.2f}")

    section("CALENDAR-YEAR RETURNS %  (first and last years partial)")
    keep = list(variants)[:4] + ["Equal weight, 7 ETFs", "Rotation sleeve (top3 12M abs)",
                                 "Live ETF strategy (blend)", "Nifty 500 buy&hold"]
    yr = {}
    for k in keep:
        c = curves[k]
        ends = c.resample("YE").last()
        prev = ends.shift(1).fillna(c.iloc[0])
        yr[k[:15]] = (ends / prev - 1) * 100
    yr = pd.DataFrame(yr)
    yr.index = yr.index.year
    print(yr.to_string(float_format=lambda x: f"{x:,.1f}"))

    section("DOES THE SIGNAL PREDICT ANYTHING?  mean next-month return by state (core universe)")
    print(signal_test(prices, CORE, sigs).to_string(float_format=fmt))

    section("PAIRED BLOCK BOOTSTRAP vs A (6-month blocks, 5000 resamples)")
    for name in list(variants)[1:4]:
        b = bootstrap_diff(curves[name], curves[list(variants)[0]])
        print(f"  {name:<36} dCAGR [{b['dCAGR 95%'][0]:+.2f}, {b['dCAGR 95%'][1]:+.2f}] pts   "
              f"dCAGR/vol [{b['dRet/vol 95%'][0]:+.2f}, {b['dRet/vol 95%'][1]:+.2f}]   "
              f"P(better) {b['P(ret/vol better)']:.0%}")

    section("SENSITIVITY  (core universe, Rs20/leg)")
    sens = []

    def add(group, name, sg=sigs, carry=0.0, **kw):
        eq = rebase(simulate(prices, CORE, build_schedule(sg, CORE, **kw), short_carry_pa=carry)[0])
        on = np.mean([g["on"] for g in sg if prices.index[g["e"]] >= COMMON_START])
        sens.append({"group": group, "case": name, **stats(eq), "signal on%": on * 100})

    for gate in ["on", "off", "always"]:
        add("gate", f"B short worst, gate={gate}", hedge="worst", gate=gate)
        add("gate", f"C short Nifty, gate={gate}", hedge="nifty", gate=gate)
        add("gate", f"D cut to 70%, gate={gate}", hedge="derisk", gate=gate)
    add("gate", f"constant long {1 - 0.3 * on_share:.0%} (D's average exposure)",
        hedge="derisk", gate="always", w=0.3 * on_share)
    for w in [0.05, 0.10, 0.20, 0.40, 0.50]:
        add("weight", f"B short worst {w:.0%}", hedge="worst", w=w)
        add("weight", f"C short Nifty {w:.0%}", hedge="nifty", w=w)
    for n in [3, 5]:
        add("n_long", f"A top {n}", n_long=n)
        add("n_long", f"B top {n}", n_long=n, hedge="worst")
    for cs, cl in [(10, 250), (40, 250), (60, 250), (20, 120)]:
        sg = monthly_signals(prices, CORE, corr_s=cs, corr_l=cl)
        add("corr window", f"B corr {cs}/{cl}", sg=sg, hedge="worst")
        add("corr window", f"C corr {cs}/{cl}", sg=sg, hedge="nifty")
    sg = monthly_signals(prices, CORE, score_mode="rank")
    add("score", "A rank-average score", sg=sg)
    add("score", "B rank-average score", sg=sg, hedge="worst")
    add("carry", "B with 3% p.a. borrow cost", hedge="worst", carry=-0.03)
    add("carry", "C with 5% p.a. futures premium earned", hedge="nifty", carry=0.05)
    sens = pd.DataFrame(sens).set_index(["group", "case"])
    print(sens.to_string(float_format=fmt))
    sens.to_csv(_BT_DIR / "corr_hedge_sensitivity.csv")

    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(12, 8.5), sharex=True, height_ratios=[2.4, 1])
    for k in list(variants)[:4] + ["Equal weight, 7 ETFs", "Nifty 500 buy&hold"]:
        ax.plot(curves[k].index, curves[k].values, label=k, lw=1.4)
        ax2.plot(curves[k].index, (curves[k] / curves[k].cummax() - 1) * 100, lw=1.0)
    ax.set_yscale("log"); ax.grid(alpha=0.3); ax.legend(fontsize=8)
    ax.set_title("Long momentum + correlation-gated hedge on NSE ETFs (Rs20/leg, cash 5.5%)")
    ax2.set_title("Drawdown %", fontsize=9); ax2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(_BT_DIR / "corr_hedge_equity_curve.png", dpi=110)
    pd.DataFrame(curves).to_csv(_BT_DIR / "corr_hedge_equity.csv")
    print(f"\nChart -> {_BT_DIR / 'corr_hedge_equity_curve.png'}")


if __name__ == "__main__":
    main()
