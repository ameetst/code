"""
regime_on_filtered_universe: the regime score can be computed on only the stocks that pass
MDTV + min CMP + min market cap, instead of the whole universe. Default is OFF.

These tests use a small synthetic universe (no live data files, no config writes): 250 healthy
stocks priced above the CMP floor and 50 low-priced stocks in a steady downtrend, so the filtered
score is measurably higher than the whole-universe score.
"""
import datetime
import json

import numpy as np
import pandas as pd
import pytest

import momentum_lib as ml
from webapp.core import regime

N_GOOD, N_PENNY, N_DAYS = 250, 50, 320
WINDOWS = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}


@pytest.fixture(scope="module")
def universe():
    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-06-02", periods=N_DAYS)
    rows, names = [], []
    for i in range(N_GOOD):
        r = rng.normal(0.0006, 0.012, N_DAYS)
        rows.append(150 * np.exp(np.cumsum(r))); names.append(f"GOOD{i}")
    for i in range(N_PENNY):
        r = rng.normal(-0.003, 0.006, N_DAYS)
        rows.append(20 * np.exp(np.cumsum(r))); names.append(f"PENNY{i}")
    nifty = 20000 * np.exp(np.cumsum(rng.normal(0.0004, 0.008, N_DAYS)))
    prices = pd.DataFrame(rows + [nifty], index=names + ["NIFTY500"], columns=dates)
    return prices, prices.loc["NIFTY500"].copy(), names


def _run(universe, *, flag, min_cmp=50.0):
    prices, nifty, tickers = universe
    return ml.compute_universe_rankings(
        prices, nifty, tickers, volume_df=None, min_cmp=min_cmp, min_market_cap=0.0,
        eq_series_filter=False, circuit_filter_enabled=False,
        stockdb_csv_path="does_not_exist.csv", windows=WINDOWS, min_n=5, max_n=30,
        new_entry_threshold=0.40, dyn_n_full_score=0.75, regime_filtered_universe=flag)


def test_default_is_off_and_round_trips_through_save_config(tmp_path):
    assert ml.CONFIG_DEFAULTS["regime_on_filtered_universe"] is False
    ml.save_config({**ml.CONFIG_DEFAULTS, "regime_on_filtered_universe": True}, str(tmp_path))
    assert ml.load_config(str(tmp_path))["regime_on_filtered_universe"] is True


def test_old_config_file_without_the_key_loads_as_off(tmp_path):
    (tmp_path / ml.CONFIG_FILENAME).write_text(json.dumps({"min_n": 5, "max_n": 30}))
    assert ml.load_config(str(tmp_path))["regime_on_filtered_universe"] is False


def test_flag_off_uses_whole_universe(universe):
    _, score, detail = _run(universe, flag=False)
    assert detail["regime_universe"] == "whole"
    assert detail["regime_universe_n"] == N_GOOD + N_PENNY
    assert score == pytest.approx(detail["whole_score"], abs=1e-4)


def test_flag_on_uses_only_stocks_passing_the_filters(universe):
    _, score, detail = _run(universe, flag=True)
    assert detail["regime_universe"] == "filtered"
    assert detail["regime_universe_n"] == N_GOOD          # the 50 sub-Rs50 stocks are out
    assert score == pytest.approx(detail["filtered_score"], abs=1e-4)
    assert detail["filtered_score"] > detail["whole_score"]   # downtrending pennies dragged the whole score down
    assert detail["filtered_dynamic_n"] >= detail["whole_dynamic_n"]


def test_both_variants_are_reported_whichever_flag_is_set(universe):
    keys = ("whole_score", "whole_dynamic_n", "whole_allow_new", "filtered_score",
            "filtered_dynamic_n", "filtered_allow_new", "filtered_universe_n")
    d_off = _run(universe, flag=False)[2]
    d_on = _run(universe, flag=True)[2]
    for k in keys:
        assert d_off[k] == d_on[k]


def test_ranking_is_unaffected_by_the_flag(universe):
    r_off = _run(universe, flag=False)[0]
    r_on = _run(universe, flag=True)[0]
    pd.testing.assert_series_equal(r_off["RANK"], r_on["RANK"])
    pd.testing.assert_series_equal(r_off["COMPOSITE"], r_on["COMPOSITE"])


def test_with_no_filters_the_flag_changes_almost_nothing(universe):
    """min_cmp=0 -> every stock passes, so the filtered population is the whole universe. The only
    residual difference is the NIFTY500 row, which the whole-universe EMA breadth includes."""
    _, s_off, d_off = _run(universe, flag=False, min_cmp=0.0)
    _, s_on, d_on = _run(universe, flag=True, min_cmp=0.0)
    assert d_on["filtered_universe_n"] == N_GOOD + N_PENNY
    assert abs(s_on - s_off) < 0.01


def test_too_small_a_filtered_universe_falls_back_to_whole(universe):
    _, score, detail = _run(universe, flag=True, min_cmp=1e9)   # nothing passes
    assert detail["filtered_universe_n"] == 0
    assert detail["regime_universe"] == "whole (filtered universe too small)"
    assert score == pytest.approx(detail["whole_score"], abs=1e-4)


def test_history_entry_is_tagged_only_when_the_filtered_universe_was_used(tmp_path, monkeypatch):
    monkeypatch.setattr(regime, "DATA_DIR", tmp_path)
    base = {"breadth_score": 0.5, "momentum_score": 0.4, "dynamic_n": 16}
    day = datetime.date(2026, 12, 1)
    regime.record_today("U", 0.41, {**base, "regime_universe": "whole"}, today=day)
    regime.record_today("U", 0.48, {**base, "regime_universe": "filtered"}, today=day + datetime.timedelta(days=1))
    hist = json.loads((tmp_path / "U_regime_history.json").read_text())
    assert "Regime Universe" not in hist[0]                  # flag off: entry byte-identical to before
    assert hist[1]["Regime Universe"] == "filtered"
