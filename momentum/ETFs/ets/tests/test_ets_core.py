import numpy as np
import pandas as pd
import pytest

import synth
import ets_core as core

CFG = synth.CFG


def _stock_df(n=100, seed=0):
    rng = np.random.default_rng(seed)
    names = [f"X{i:03d}" for i in range(n)]
    comp = np.sort(rng.uniform(0.2, 4.0, n))[::-1]
    df = pd.DataFrame({"RANK": np.arange(1, n + 1, dtype=float), "COMPOSITE": comp,
                       "PCT_FROM_52H": -5.0, "REL_52H_DD": -3.0, "MCAP_ELIGIBLE": True,
                       "RES_MOM": 1.0}, index=names)
    px = pd.Series(200.0, index=names)
    return df, px


# ---- theme scoring parity with the live ETF engine -------------------------------------------
def test_sharpe_and_clenow_match_live_etf_module():
    etf = pytest.importorskip("etf_momentum_ranking") if False else None
    import importlib.util, sys, pathlib
    p = pathlib.Path(__file__).resolve().parents[2] / "etf_momentum_ranking.py"
    spec = importlib.util.spec_from_file_location("etf_momentum_ranking", p)
    try:
        mod = importlib.util.module_from_spec(spec)
        sys.modules["etf_momentum_ranking"] = mod
        spec.loader.exec_module(mod)
    except Exception as e:                      # live module not importable here -> skip, don't fake
        pytest.skip(f"live ETF module not importable: {e}")
    rng = np.random.default_rng(3)
    s = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.01, 400))))
    rf = CFG["THEME_RF_ANNUAL"] / 252
    assert core.sharpe_score(s, 126, rf) == pytest.approx(mod.sharpe_score(s, 126, rf), rel=1e-9)
    assert core.sharpe_score(s, 63, rf) == pytest.approx(mod.sharpe_score(s, 63, rf), rel=1e-9)
    assert core.clenow_score(s, 90, 250, 0.15) == pytest.approx(mod.clenow_score(s, 90, 250, 0.15), rel=1e-9)


def test_theme_needs_min_rows_and_screen():
    days = pd.bdate_range("2020-01-01", periods=400)
    good = pd.Series(np.linspace(100, 200, 400), index=days)
    short = pd.Series(np.linspace(100, 120, 400), index=days)
    short.iloc[:300] = np.nan                                  # only 100 rows -> never scored
    crashed = pd.Series(np.concatenate([np.linspace(100, 200, 300), np.linspace(200, 120, 100)]), index=days)
    sc = core.theme_scores(pd.DataFrame({"G": good, "S": short, "C": crashed}), CFG)
    assert "S" not in sc.index
    assert bool(sc.loc["C", "SCREEN_PASS"]) is False          # >25% below 52-week high
    assert sc.loc["G", "THEME_RANK"] == 1.0
    assert np.isnan(sc.loc["C", "THEME_RANK"])


def test_ranked_themes_one_per_family():
    scores = pd.DataFrame({"THEME_RANK": [1.0, 2.0, 3.0]}, index=["A1", "A2", "B1"])
    meta = pd.DataFrame({"family": ["FAM_A", "FAM_A", "FAM_B"], "index_type": ["SECTOR"] * 3}, index=scores.index)
    assert core.ranked_themes(scores, meta) == ["A1", "B1"]


# ---- exit rules --------------------------------------------------------------------------------
def test_exit_rules():
    row = lambda **k: pd.Series({"PCT_FROM_52H": -5.0, "RANK": 10.0, "REL_52H_DD": -3.0, **k})
    assert core.exit_reason(row(PCT_FROM_52H=-26.0), 3, CFG) == "52H"                 # overrides lock
    assert core.exit_reason(row(RANK=np.nan), 3, CFG) == "FILTER"
    assert core.exit_reason(None, 3, CFG) == "FILTER"
    assert core.exit_reason(row(REL_52H_DD=-30.0), 10, CFG) is None                   # locked
    assert core.exit_reason(row(REL_52H_DD=-30.0), 28, CFG) == "REL_DD"
    assert core.exit_reason(row(RANK=91.0), 27, CFG) is None
    assert core.exit_reason(row(RANK=91.0), 28, CFG) == "RANK"
    assert core.exit_reason(row(RANK=90.0), 60, CFG) is None


# ---- eligibility -------------------------------------------------------------------------------
def test_quality_floor_is_universe_percentile():
    df, px = _stock_df(100)
    ok = core.eligible_stocks(df, px, CFG)
    assert ok.sum() == 25 or ok.sum() == 26                   # top quartile of 100
    assert ok.loc["X000"] and not ok.loc["X060"]


def test_eligibility_gates():
    df, px = _stock_df(100)
    df.loc["X000", "RES_MOM"] = -0.1
    df.loc["X001", "PCT_FROM_52H"] = -30.0
    df.loc["X002", "RANK"] = np.nan
    df.loc["X003", "MCAP_ELIGIBLE"] = False
    px.loc["X004"] = 40.0
    ok = core.eligible_stocks(df, px, CFG)
    assert not any(ok.loc[f"X00{i}"] for i in range(5))
    assert ok.loc["X005"]


# ---- selection -----------------------------------------------------------------------------------
def _setup_theme_universe(n=100):
    df, px = _stock_df(n)
    names = list(df.index)
    members = {"T_SEC1": set(names[0:50]), "T_SEC2": set(names[10:60]), "T_BROAD": set(names)}
    meta = pd.DataFrame({"index_type": ["SECTOR", "SECTOR", "BROAD"], "family": ["F1", "F2", "BL"]},
                        index=list(members))
    return df, px, members, meta


def test_theme_cap_and_specificity_attribution():
    df, px, members, meta = _setup_theme_universe()
    cfg = dict(CFG, N=15, THEME_CAP=3, BROAD_THEME_CAP=2, POOL_MIN=1)
    sel = core.select_portfolio(df, px, {}, cfg, ranked=["T_SEC1", "T_SEC2", "T_BROAD"], meta=meta,
                                members_fn=lambda th: members[th])
    counts = pd.Series(sel.theme_of).value_counts().to_dict()
    assert counts.get("T_SEC1", 0) <= 3 and counts.get("T_SEC2", 0) <= 3 and counts.get("T_BROAD", 0) <= 2
    # a stock in both T_SEC1 and T_BROAD is attributed to the sector theme, never the broad one
    for s, th in sel.theme_of.items():
        if s in members["T_SEC1"]:
            assert th == "T_SEC1"
    assert len(sel.targets) <= 8                               # 3 + 3 + 2 caps bind -> unfilled slots stay cash


def test_unfilled_slots_stay_cash_not_filled_with_junk():
    df, px, members, meta = _setup_theme_universe()
    cfg = dict(CFG, N=15, THEME_CAP=3, BROAD_THEME_CAP=2, POOL_MIN=1)
    sel = core.select_portfolio(df, px, {}, cfg, ranked=["T_SEC1"], meta=meta, members_fn=lambda th: members[th])
    elig = core.eligible_stocks(df, px, cfg)
    assert set(sel.targets) <= set(elig[elig].index)
    assert len(sel.targets) == 3


def test_buffer_keeps_incumbent_inside_rank_and_drops_outside():
    df, px, members, meta = _setup_theme_universe(200)
    cfg = dict(CFG, N=5, THEME_CAP=5, POOL_MIN=1, BUFFER_RANK=25, QUALITY_FLOOR_PCTL=0, K_THEMES=1, K_KEEP=1)
    # make T_SEC1 = X000..X049
    held_in = {"X020": pd.Timestamp("2020-01-01")}             # pool rank 21 <= 25 -> kept
    held_out = {"X040": pd.Timestamp("2020-01-01")}            # pool rank 41 > 25  -> dropped
    sel = core.select_portfolio(df, px, {**held_in, **held_out}, cfg, ranked=["T_SEC1"], meta=meta,
                                members_fn=lambda th: members[th])
    assert "X020" in sel.kept
    assert "X040" not in sel.targets and sel.dropped["X040"] == "buffer_rank"
    assert sel.targets[0] == "X020"                            # incumbents are filled first


def test_incumbent_outside_valid_themes_is_dropped():
    df, px, members, meta = _setup_theme_universe()
    cfg = dict(CFG, N=5, POOL_MIN=1, QUALITY_FLOOR_PCTL=0, K_THEMES=1, K_KEEP=1)
    sel = core.select_portfolio(df, px, {"X080": pd.Timestamp("2020-01-01")}, cfg, ranked=["T_SEC1"], meta=meta,
                                members_fn=lambda th: members[th])
    assert sel.dropped["X080"] == "not_in_pool"


def test_pool_widens_to_k_max_when_thin():
    df, px, members, meta = _setup_theme_universe()
    members["T_SEC1"] = set(list(df.index)[:5])                # tiny first theme
    cfg = dict(CFG, N=10, POOL_MIN=20, QUALITY_FLOOR_PCTL=0, K_THEMES=1, K_KEEP=1, K_MAX=3)
    sel = core.select_portfolio(df, px, {}, cfg, ranked=["T_SEC1", "T_SEC2", "T_BROAD"], meta=meta,
                                members_fn=lambda th: members[th])
    assert sel.diag["widened"] is True
    assert sel.diag["pool_new"] >= 20


def test_exclude_prevents_immediate_rebuy():
    df, px, members, meta = _setup_theme_universe()
    cfg = dict(CFG, N=5, POOL_MIN=1, QUALITY_FLOOR_PCTL=0, K_THEMES=1, K_KEEP=1)
    sel = core.select_portfolio(df, px, {}, cfg, ranked=["T_SEC1"], meta=meta, members_fn=lambda th: members[th],
                                exclude={"X000"})
    assert "X000" not in sel.targets


def test_buffer_off_is_fresh_selection():
    df, px, members, meta = _setup_theme_universe(200)
    cfg = dict(CFG, N=5, POOL_MIN=1, QUALITY_FLOOR_PCTL=0, K_THEMES=1, K_KEEP=1, BUFFER_ENABLED=False)
    sel = core.select_portfolio(df, px, {"X020": pd.Timestamp("2020-01-01")}, cfg, ranked=["T_SEC1"], meta=meta,
                                members_fn=lambda th: members[th])
    assert sel.kept == []
    assert sel.targets == ["X000", "X001", "X002", "X003", "X004"]


def test_fixed_pool_mode_has_no_theme_caps():
    df, px, members, meta = _setup_theme_universe()
    cfg = dict(CFG, N=15, POOL_MIN=1, QUALITY_FLOOR_PCTL=0)
    sel = core.select_portfolio(df, px, {}, cfg, fixed_pool=set(df.index))
    assert len(sel.targets) == 15 and sel.targets[0] == "X000"


# ---- data hygiene ------------------------------------------------------------------------------
def test_theme_with_glitch_in_window_is_not_scored():
    days = pd.bdate_range("2020-01-01", periods=400)
    ok = pd.Series(np.linspace(100, 200, 400), index=days)
    bad = ok.copy()
    bad.iloc[350] = 0.05                                       # vendor print: price collapses for one day
    sc = core.theme_scores(pd.DataFrame({"OK": ok, "BAD": bad}), CFG)
    assert "OK" in sc.index and "BAD" not in sc.index


def test_clean_theme_prices_removes_reverting_spike_only():
    import ets_data as D
    days = pd.bdate_range("2020-01-01", periods=10)
    s = pd.Series([100, 101, 0.1, 102, 103, 104, 105, 106, 107, 108.0], index=days)
    jump = pd.Series([100, 101, 102, 103, 500, 501, 502, 503, 504, 505.0], index=days)  # permanent re-base
    out = D.clean_theme_prices(pd.DataFrame({"S": s, "J": jump}), 1.2)
    assert out["S"].iloc[2] == 101                              # spike replaced by previous valid price
    assert out["J"].iloc[4] == 500                              # genuine level change is left alone
