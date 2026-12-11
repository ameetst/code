"""Full Rankings "MDTV 12M (Cr)" column: median daily traded value over 12 months (TURNOVER_12M)."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

import momentum_lib as ml
from webapp.core import config_store, rankings


def _bundle(with_volume=True):
    cols = {c: [1.0, 1.0, 1.0] for c in rankings.FULL_DISPLAY_COLUMNS}
    cols["RANK"] = [1, 2, 3]
    cols["SERIES"] = ["EQ"] * 3
    if with_volume:
        cols["TURNOVER_12M"] = [2.5, 1234.567, np.nan]
    result = pd.DataFrame(cols, index=["AAA", "BBB", "CCC"])
    return SimpleNamespace(result=result, regime_detail={"dynamic_n": 2}, purchase_block=None)


def test_column_is_last_and_sortable():
    bundle = _bundle()
    assert rankings.full_display_columns(bundle)[-1] == "TURNOVER_12M"
    assert rankings.FULL_COLUMN_LABELS["TURNOVER_12M"] == "MDTV 12M (Cr)"
    assert rankings.sort_options(mdtv=True)[-1] == "TURNOVER_12M"
    rows = rankings.full_rankings_rows(bundle, "All", "TURNOVER_12M", 10, -20.0)
    assert [r["ticker"] for r in rows] == ["BBB", "AAA", "CCC"]          # largest first, blank last
    assert [r["cells"][-1] for r in rows] == ["1,234.57", "2.50", "—"]


def test_column_hidden_without_volume_data():
    bundle = _bundle(with_volume=False)
    assert "TURNOVER_12M" not in rankings.full_display_columns(bundle)
    assert "TURNOVER_12M" not in rankings.sort_options()
    assert rankings.full_rankings_rows(bundle, "All", "TURNOVER_12M", 10, -20.0)[0]["ticker"] == "AAA"


def test_value_is_median_close_times_volume_over_252_days():
    days = list(range(300))
    prices = pd.DataFrame([[100.0] * 300], index=["AAA"], columns=days)
    # the 48 oldest days are huge and must fall outside the 12-month window
    volume = pd.DataFrame([[10_000_000.0] * 48 + [200_000.0] * 252], index=["AAA"], columns=days)
    out = ml.compute_turnover(prices, volume, ["AAA"])
    assert out.loc["AAA", "TURNOVER_12M"] == 2.0          # 100 x 200,000 = Rs 2 crore


def test_filter_uses_the_12_month_median_only():
    """ADTV_ELIGIBLE (the ranking gate) on the real workbook follows TURNOVER_12M and ignores TURNOVER_6M."""
    cfg = config_store.load_config()
    result = rankings.get_bundle(cfg).result
    passes_12m = result["TURNOVER_12M"] >= cfg["min_turnover"]
    only_6m = (result["TURNOVER_6M"] >= cfg["min_turnover"]) & ~passes_12m
    assert (result["ADTV_ELIGIBLE"].astype(bool) == passes_12m).all()
    assert result.loc[only_6m, "RANK"].isna().all()
