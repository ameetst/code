"""Phase 2 reproduction gate: the harness's replay of the live-engine research study must match the
stored reference run (vol-sizing study, full NSEAll run) to numerical precision."""
import pytest

import ets_data as D
import ets_replay as R

CACHE_OK = (D.CACHE_DIR / "_data.pkl").exists()


@pytest.mark.skipif(not CACHE_OK, reason="ranking cache not available")
def test_replay_reproduces_vol_sizing_reference():
    sd = D.StockData.from_cache()
    res = R.replay_live_equal(sd)
    for series in ("EQUAL", "NIFTY500"):
        for k in ("CAGR%", "AnnVol%", "MaxDD%", "FinalEquity"):
            assert res[series][k] == pytest.approx(R.REFERENCE[series][k], rel=1e-7), (series, k)
