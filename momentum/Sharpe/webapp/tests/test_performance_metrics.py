"""Performance Tracker metrics (ml.performance_metric_rows): risk/return figures from the equity
history."""
import datetime
import re

import numpy as np
import pytest

import momentum_lib as ml


def _history(port_returns, bench_returns, start=datetime.date(2026, 1, 1)):
    rows, p, b = [], 100.0, 100.0
    for i, (rp, rb) in enumerate(zip(port_returns, bench_returns)):
        p, b = p * (1 + rp), b * (1 + rb)
        day = (start + datetime.timedelta(days=i)).isoformat()
        rows.append({"date": day, "price_date": day, "portfolio_nav": p, "benchmark_nav": b})
    return rows


def test_runs_on_the_same_price_date_count_as_one_day():
    rows = _history([0.01, 0.02, 0.001], [0.01, -0.01, 0.0])
    rows[2]["price_date"] = rows[1]["price_date"]                 # a weekend run
    r = ml.performance_daily_returns(rows)
    assert len(r) == 2
    assert r["portfolio_nav"].iloc[1] == pytest.approx(1.02 * 1.001 - 1)


def test_ratios_match_their_definitions():
    rng = np.random.default_rng(0)
    bench = rng.normal(0.0004, 0.01, 60)
    port = 0.5 * bench + rng.normal(0.001, 0.004, 60)
    m = ml.performance_risk_metrics(_history(port, bench))
    excess = port - 0.07 / 252
    assert m["sharpe"] == pytest.approx(excess.mean() / port.std(ddof=1) * 252 ** 0.5)
    assert m["sortino"] == pytest.approx(excess.mean() / np.sqrt(np.mean(np.minimum(excess, 0) ** 2)) * 252 ** 0.5)
    assert m["vol"] == pytest.approx(port.std(ddof=1) * 252 ** 0.5 * 100)
    assert m["beta"] == pytest.approx(np.cov(port, bench)[0, 1] / bench.var(ddof=1))
    active = port - bench
    assert m["info_ratio"] == pytest.approx(active.mean() / active.std(ddof=1) * 252 ** 0.5)
    assert m["up_capture"] == pytest.approx(port[bench > 0].mean() / bench[bench > 0].mean() * 100)
    assert m["down_capture"] == pytest.approx(port[bench < 0].mean() / bench[bench < 0].mean() * 100)


def test_cagr_and_calmar_blank_until_a_year_then_filled():
    short = ml.performance_risk_metrics(_history([0.001] * 100, [0.0] * 100))
    assert short["cagr"] is None and short["calmar"] is None
    returns = [-0.05] + [0.001] * 399
    long = ml.performance_risk_metrics(_history(returns, [0.0] * 400))
    nav = np.prod([1 + r for r in returns])
    assert long["cagr"] == pytest.approx((nav ** (365 / 399) - 1) * 100)
    assert long["calmar"] == pytest.approx(long["cagr"] / 5.0)


def test_too_little_history_leaves_ratios_blank():
    m = ml.performance_risk_metrics(_history([0.01] * 5, [0.01] * 5))
    assert all(v is None for v in m.values())


def test_boxes_are_two_rows_of_four_even_with_no_data():
    rows = ml.performance_metric_rows([])
    assert [len(r) for r in rows] == [4, 4]
    assert [b["label"] for b in rows[0]] == ["CAGR", "Calmar Ratio", "Sharpe Ratio", "Sortino Ratio"]
    assert rows[0][0]["value"] == "—"


def test_webapp_shows_the_boxes_above_the_chart():
    from webapp.app import create_app
    html = create_app().test_client().get("/performance").data.decode()
    labels = re.findall(r'<p class="metric-label">(.*?)</p>', html)
    assert labels[:4] == ["Portfolio NAV", "Benchmark NAV", "Alpha", "Max Drawdown"]
    assert len(labels) == 12 and "Sharpe Ratio" in labels and "Win Rate" not in labels
    assert html.index("Up | Down Capture") < html.index('id="equity-chart-root"')
