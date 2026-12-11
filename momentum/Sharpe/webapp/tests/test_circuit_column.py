"""Full Rankings "Circuit Hits (UC/LC)" column: upper / lower circuit closes over the last 252 days."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

import momentum_lib as ml
from webapp.core import config_store, rankings


def _bundle(no_band=frozenset({"CCC"})):
    cols = {c: [1.0] * 4 for c in rankings.FULL_DISPLAY_COLUMNS}
    cols.update(RANK=[1, 2, 3, 4], SERIES=["EQ"] * 4, UC_COUNT=[2, 7, 25, 0], LC_COUNT=[8, 1, 5, 0])
    result = pd.DataFrame(cols, index=["AAA", "BBB", "CCC", "DDD"])
    return SimpleNamespace(result=result, regime_detail={"dynamic_n": 2}, purchase_block=None, no_band=no_band)


def test_text_and_sort_on_total_with_no_band_last():
    bundle = _bundle()
    assert rankings.full_display_columns(bundle)[-1] == "CIRCUIT_HITS"
    assert rankings.sort_options(circuit=True)[-1] == "CIRCUIT_HITS"
    rows = rankings.full_rankings_rows(bundle, "All", "CIRCUIT_HITS", 10, -20.0)
    assert [(r["ticker"], r["cells"][-1]) for r in rows] == [
        ("AAA", "2 / 8"), ("BBB", "7 / 1"), ("DDD", "0 / 0"), ("CCC", "No band")]


def test_column_hidden_without_price_bands():
    bundle = _bundle(no_band=None)
    assert "CIRCUIT_HITS" not in rankings.full_display_columns(bundle)
    assert "CIRCUIT_HITS" not in rankings.sort_options()


def test_text_round_trips_every_count_pair():
    uc, lc = np.meshgrid(np.arange(0, 253, 3), np.arange(0, 253, 7))
    frame = pd.DataFrame({"UC_COUNT": uc.ravel(), "LC_COUNT": lc.ravel()})
    keys = ml.circuit_hits_keys(frame, frozenset())
    assert [ml.circuit_hits_text(k) for k in keys] == [f"{u} / {l}" for u, l in zip(uc.ravel(), lc.ravel())]


def test_counts_are_filled_even_with_the_circuit_filter_off():
    cfg = dict(config_store.load_config(), circuit_filter_enabled=False)
    bundle = rankings.get_bundle(cfg)
    expected = ml.compute_circuit_hits(bundle.prices_df, list(bundle.result.index), str(rankings.STOCKDB_CSV))
    assert (bundle.result["UC_COUNT"] == expected["UC_COUNT"].reindex(bundle.result.index)).all()
    assert bundle.result["TOTAL_CIRCUIT_HITS"].sum() > 0
    assert bundle.no_band
