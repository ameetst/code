"""
ets_core.py -- pure selection logic for the ETF-Theme Stock Sleeve (ETS), spec v1.0.

Everything here is a deterministic function of its inputs: no file access, no clock, no randomness.
The same functions are used by the backtest harness and, later, the read-only paper-trade module.

Spec reference: ../ETF_Theme_Stock_Sleeve_Spec_and_Plan.md (Part A4).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
SPECIFICITY = {"SECTOR": 0, "THEMATIC": 0, "STYLE": 0, "SIZE": 1, "BROAD": 2}
CAPPED_AS_FAMILY = {"SIZE", "BROAD"}   # BROAD_THEME_CAP applies per family for these index types


def load_config(path=None, **overrides) -> dict:
    p = Path(path) if path else HERE / "ets_config.json"
    cfg = {k: v for k, v in json.loads(p.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    cfg.update(overrides)
    return cfg


# ---------------------------------------------------------------------------------------------
# Theme scoring -- a faithful port of the live ETF engine (etf_momentum_ranking.py)
# ---------------------------------------------------------------------------------------------
def sharpe_score(series: pd.Series, window: int, daily_rf: float, ann: int = 252) -> float:
    clean = series.dropna()
    if len(clean) < window + 1:
        return np.nan
    w = clean.iloc[-window - 1:]
    log_ret = np.log(w / w.shift(1)).dropna()
    excess = log_ret - daily_rf
    sd = excess.std()
    if sd == 0 or np.isnan(sd):
        return np.nan
    return float(excess.mean() / sd * np.sqrt(ann))


def clenow_score(series: pd.Series, window: int, td: int, gap_max: float) -> float:
    px = series.dropna()
    px = px[px > 0]
    if len(px) < window:
        return np.nan
    p = px.iloc[-window:].values.astype(float)
    if np.any(np.abs(np.diff(p) / p[:-1]) > gap_max):
        return np.nan
    x = np.arange(window, dtype=float)
    y = np.log(p)
    if np.std(y) == 0:
        return np.nan
    slope = np.cov(x, y, bias=True)[0, 1] / np.var(x)
    r2 = np.corrcoef(x, y)[0, 1] ** 2
    return float((np.exp(slope * td) - 1.0) * 100.0 * r2)


def _z(s: pd.Series) -> pd.Series:
    mu, sd = s.mean(), s.std()
    if sd == 0 or np.isnan(sd):
        return pd.Series(0.0, index=s.index)
    return (s - mu) / sd


def theme_scores(theme_px: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Score every theme from its price history up to the last row of `theme_px` (date x theme).

    Mirrors etf_momentum_ranking.build_ranking: Sharpe 6M/3M (rf 5%), Clenow 90D with gap rule,
    52-week-high screen, z-scores over screen-pass themes, 50/50 Sharpe/Clenow blend.
    Themes with fewer than THEME_MIN_ROWS valid rows are not scored (never ranked).
    """
    rf = cfg["THEME_RF_ANNUAL"] / cfg["ANNUALIZE"]
    rows = []
    for th in theme_px.columns:
        s = theme_px[th].dropna()
        if len(s) < cfg["THEME_MIN_ROWS"]:
            continue
        tail = s.tail(cfg["THEME_MIN_ROWS"])
        # data hygiene (same rule as the rotation sleeve): non-positive price or a >|1.2| one-day log move
        # inside the window means a vendor glitch -> the theme is not scored this month
        if (tail <= 0).any() or np.log(tail).diff().abs().max() > cfg["HYGIENE_MAX_LOGRET"]:
            continue
        close = float(s.iloc[-1])
        hi = float(s.tail(252).max())
        pct_from_high = (hi - close) / hi if hi > 0 else np.nan
        rows.append({
            "theme": th,
            "SHARPE_6M": sharpe_score(s, cfg["WINDOW_6M"], rf, cfg["ANNUALIZE"]),
            "SHARPE_3M": sharpe_score(s, cfg["WINDOW_3M"], rf, cfg["ANNUALIZE"]),
            "CLENOW_90D": clenow_score(s, cfg["CLENOW_WINDOW"], cfg["CLENOW_TD"], cfg["CLENOW_GAP"]),
            "PCT_FROM_HIGH": pct_from_high,
            "SCREEN_PASS": bool(np.isnan(pct_from_high) or pct_from_high <= cfg["THEME_MAX_DD"]),
        })
    if not rows:
        return pd.DataFrame(columns=["SHARPE_6M", "SHARPE_3M", "CLENOW_90D", "PCT_FROM_HIGH",
                                     "SCREEN_PASS", "BLEND", "THEME_RANK"])
    df = pd.DataFrame(rows).set_index("theme")
    ok = df["SCREEN_PASS"]
    z6 = pd.Series(np.nan, index=df.index)
    z3 = pd.Series(np.nan, index=df.index)
    zc = pd.Series(np.nan, index=df.index)
    if ok.sum() > 0:
        z6[ok] = _z(df.loc[ok, "SHARPE_6M"])
        z3[ok] = _z(df.loc[ok, "SHARPE_3M"])
        zc[ok] = _z(df.loc[ok, "CLENOW_90D"])
    w6, w3 = cfg["THEME_W6"], cfg["THEME_W3"]
    sh = pd.Series(np.nan, index=df.index)
    both = z6.notna() & z3.notna()
    sh[both] = w6 * z6[both] + w3 * z3[both]
    sh[z6.notna() & z3.isna()] = w6 * z6[z6.notna() & z3.isna()]
    sh[z6.isna() & z3.notna()] = w3 * z3[z6.isna() & z3.notna()]
    wS, wC = cfg["THEME_BLEND_SHARPE"], cfg["THEME_BLEND_CLENOW"]
    bl = pd.Series(np.nan, index=df.index)
    b = sh.notna() & zc.notna()
    bl[b] = wS * sh[b] + wC * zc[b]
    bl[sh.notna() & zc.isna()] = wS * sh[sh.notna() & zc.isna()]
    bl[sh.isna() & zc.notna()] = wC * zc[sh.isna() & zc.notna()]
    df["BLEND"] = bl
    df["THEME_RANK"] = np.nan
    inv = df[ok]
    if len(inv):
        df.loc[ok, "THEME_RANK"] = inv["BLEND"].rank(ascending=False, na_option="bottom", method="first")
    return df


def ranked_themes(scores: pd.DataFrame, meta: pd.DataFrame) -> list[str]:
    """Screen-pass themes best-first, keeping only the best theme per family (spec Step 1.4)."""
    if scores.empty:
        return []
    s = scores[scores["THEME_RANK"].notna()].sort_values("THEME_RANK")
    out, seen = [], set()
    for th in s.index:
        if th not in meta.index:
            continue
        fam = meta.loc[th, "family"]
        if fam in seen:
            continue
        seen.add(fam)
        out.append(th)
    return out


# ---------------------------------------------------------------------------------------------
# Stock eligibility, attribution and selection
# ---------------------------------------------------------------------------------------------
def eligible_stocks(stock_df: pd.DataFrame, px_today: pd.Series, cfg: dict) -> pd.Series:
    """Boolean Series over stock_df.index: existing engine gates + the sleeve's quality floor."""
    d = stock_df
    ok = d["RANK"].notna() & (d["PCT_FROM_52H"] >= cfg["EXIT_52H"])
    if "MCAP_ELIGIBLE" in d:
        ok &= d["MCAP_ELIGIBLE"].astype(bool)
    ok &= px_today.reindex(d.index) >= cfg["MIN_CMP"]
    pct = d["COMPOSITE"].rank(pct=True) * 100.0           # percentile across the FULL universe
    ok &= pct >= cfg["QUALITY_FLOOR_PCTL"]
    ok &= d["RES_MOM"] > cfg["RES_MOM_MIN"]
    return ok.fillna(False)


def exit_reason(row, held_days: int, cfg: dict):
    """Existing Sharpe-engine exit rules (Phase 0 confirmed values). `row` is a stock_df row or None."""
    if row is None:
        return "FILTER"
    pct52, rank, reldd = row["PCT_FROM_52H"], row["RANK"], row["REL_52H_DD"]
    if pd.notna(pct52) and pct52 < cfg["EXIT_52H"]:
        return "52H"                                       # overrides the hold lock
    if pd.isna(rank):
        return "FILTER"
    if pd.notna(reldd) and reldd < cfg["EXIT_REL_DD"] and held_days >= cfg["MIN_HOLD_DAYS"]:
        return "REL_DD"
    if rank > cfg["EXIT_RANK"] and held_days >= cfg["MIN_HOLD_DAYS"]:
        return "RANK"
    return None


def attribute(stock: str, themes: list[str], members: dict[str, set], meta: pd.DataFrame):
    """Most specific selected theme containing `stock` (sector > size > broad); ties -> better rank."""
    best, best_key = None, None
    for pos, th in enumerate(themes):
        if stock in members[th]:
            key = (SPECIFICITY[meta.loc[th, "index_type"]], pos)
            if best_key is None or key < best_key:
                best, best_key = th, key
    return best


def _cap_key(theme: str, meta: pd.DataFrame) -> str:
    if meta.loc[theme, "index_type"] in CAPPED_AS_FAMILY:
        return "FAM:" + str(meta.loc[theme, "family"])
    return "TH:" + theme


def _cap_for(theme: str, meta: pd.DataFrame, cfg: dict) -> int:
    return cfg["BROAD_THEME_CAP"] if meta.loc[theme, "index_type"] in CAPPED_AS_FAMILY else cfg["THEME_CAP"]


@dataclass
class Selection:
    targets: list = field(default_factory=list)
    theme_of: dict = field(default_factory=dict)
    kept: list = field(default_factory=list)
    new: list = field(default_factory=list)
    dropped: dict = field(default_factory=dict)
    diag: dict = field(default_factory=dict)


def _rank_order(stock_df: pd.DataFrame, names) -> list[str]:
    sub = stock_df.loc[list(names)]
    return sub.sort_values(["COMPOSITE", "RES_MOM"], ascending=False).index.tolist()


def select_portfolio(stock_df: pd.DataFrame, px_today: pd.Series, held: dict, cfg: dict,
                     ranked: list[str] | None = None, meta: pd.DataFrame | None = None,
                     members_fn=None, fixed_pool=None, exclude=()) -> Selection:
    """Monthly target selection (spec A4 Steps 3-5).

    Modes
      theme mode   : ranked (family-deduped themes best-first) + meta + members_fn(theme)->set
      fixed pool   : fixed_pool=set of stocks (baselines B1 / B1b); no theme caps
    """
    elig = eligible_stocks(stock_df, px_today, cfg)
    elig_set = set(elig[elig].index) - set(exclude)       # `exclude`: names being sold on an exit rule this week
    sel = Selection()
    N = cfg["N"]

    if fixed_pool is not None:
        pool_new = pool_keep = {s for s in fixed_pool if s in elig_set}
        attr = {s: "POOL" for s in pool_new}
        themes_new = themes_keep = []
        members = {}
        sel.diag["mode"] = "fixed_pool"
    else:
        members = {}
        k = cfg["K_THEMES"]
        themes_new = ranked[:k]
        for th in ranked[:max(cfg["K_KEEP"], cfg["K_MAX"])]:
            members[th] = set(members_fn(th))
        pool_new = set().union(*[members[t] for t in themes_new]) & elig_set if themes_new else set()
        widened = False
        while len(pool_new) < cfg["POOL_MIN"] and k < min(cfg["K_MAX"], len(ranked)):
            k += 1
            themes_new = ranked[:k]
            pool_new = set().union(*[members[t] for t in themes_new]) & elig_set
            widened = True
        themes_keep = ranked[:cfg["K_KEEP"]]
        pool_keep = (set().union(*[members[t] for t in themes_keep]) & elig_set) if themes_keep else set()
        attr = {}
        for s in pool_new | pool_keep:
            attr[s] = attribute(s, list(dict.fromkeys(themes_keep + themes_new)), members, meta)
        sel.diag.update(mode="theme", themes_new=list(themes_new), themes_keep=list(themes_keep), widened=widened)

    sel.diag.update(pool_new=len(pool_new), pool_keep=len(pool_keep), eligible_total=len(elig_set))

    def capinfo(th):
        if fixed_pool is not None or th == "POOL":
            return None, None
        return _cap_key(th, meta), _cap_for(th, meta, cfg)

    counts: dict[str, int] = {}
    chosen: list[str] = []

    # --- incumbents (buffer) ---
    if cfg["BUFFER_ENABLED"]:
        keep_rank = {s: i + 1 for i, s in enumerate(_rank_order(stock_df, pool_keep))}
        for s in held:
            if s not in pool_keep or keep_rank.get(s, 10 ** 9) > cfg["BUFFER_RANK"]:
                sel.dropped[s] = "not_in_pool" if s not in pool_keep else "buffer_rank"
                continue
            key, cap = capinfo(attr[s])
            if key is not None and counts.get(key, 0) >= cap:
                sel.dropped[s] = "theme_cap"
                continue
            if key is not None:
                counts[key] = counts.get(key, 0) + 1
            chosen.append(s)
            sel.kept.append(s)
    else:
        for s in held:
            sel.dropped[s] = "buffer_off"

    # --- new entries ---
    for s in _rank_order(stock_df, pool_new):
        if len(chosen) >= N:
            break
        if s in chosen:
            continue
        key, cap = capinfo(attr[s])
        if key is not None and counts.get(key, 0) >= cap:
            continue
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
        chosen.append(s)
        sel.new.append(s)

    sel.targets = chosen
    sel.theme_of = {s: attr.get(s) for s in chosen}
    sel.diag["n_selected"] = len(chosen)
    sel.diag["theme_counts"] = counts
    if len(pool_new) < cfg["POOL_MIN"] and fixed_pool is None:
        sel.diag["flag"] = "POOL_THIN"
    return sel
