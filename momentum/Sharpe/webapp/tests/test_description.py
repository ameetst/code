"""
Description tab: one shared text (strategy_description.py) rendered by the webapp and by both
Streamlit dashboards, with Configuration-dependent figures filled in from the live config.
"""
import re
from pathlib import Path

import pytest

import momentum_lib as ml
import strategy_description as sd
from webapp.app import create_app

SHARPE_DIR = Path(__file__).resolve().parents[2]


def _cfg(**kw):
    cfg = dict(ml.CONFIG_DEFAULTS)
    cfg.update(capital=3_000_000, min_n=5, max_n=30, hold_rank_buffer=90, rel_dd_breach_threshold=-20,
               min_cmp=50.0, min_market_cap=1000.0, min_turnover=1.0, circuit_filter_enabled=False,
               eq_series_filter=True, regime_entry_threshold=0.4, regime_full_score=0.75)
    cfg.update(kw)
    return cfg


def _all_text(sections):
    parts = []
    for s in sections:
        parts.append(s["title"])
        for b in s["blocks"]:
            for key in ("text", "items", "header", "rows"):
                v = b.get(key)
                if isinstance(v, str):
                    parts.append(v)
                elif v:
                    parts.extend(x if isinstance(x, str) else " ".join(map(str, x)) for x in v)
    return "\n".join(parts)


def test_inr_uses_indian_grouping():
    assert sd.inr(3_000_000) == "Rs 30,00,000"
    assert sd.inr(100_000) == "Rs 1,00,000"
    assert sd.inr(999) == "Rs 999"
    assert sd.inr(12_345_678) == "Rs 1,23,45,678"
    assert sd.inr(None) == "n/a"


def test_sections_cover_the_topics_asked_for_and_have_unique_ids():
    s = sd.build_sections(_cfg())
    ids = [x["id"] for x in s]
    assert len(ids) == len(set(ids))
    for needed in ("scoring", "regime", "sizing", "exits", "config", "eligibility", "tabs"):
        assert needed in ids
    assert all(x["blocks"] for x in s)


def test_figures_follow_the_configuration():
    text = _all_text(sd.build_sections(_cfg()))
    assert "Rs 30,00,000" in text and "Rs 1,00,000" in text           # capital and capital / max positions
    assert "3.3%" in text                                              # 1 / 30
    assert "rank worse than 90".lower() in text.lower()
    assert "below -20%" in text
    other = _all_text(sd.build_sections(_cfg(capital=2_000_000, max_n=20, hold_rank_buffer=60,
                                             regime_entry_threshold=0.3, regime_full_score=0.8)))
    assert "Rs 20,00,000" in other and "Rs 1,00,000" in other and "5.0%" in other
    assert "Rank worse than 60" in other and "lower limit 0.3" in other and "upper limit 0.8" in other


def test_target_n_table_matches_the_regime_formula():
    assert sd.target_n(0.0, 5, 30, 0.75) == 5
    assert sd.target_n(0.75, 5, 30, 0.75) == 30
    assert sd.target_n(1.0, 5, 30, 0.75) == 30                         # flat above the full-size score
    assert sd.target_n(0.4, 5, 30, 0.75) == int(5 + (0.4 / 0.75) * 25) == 18
    regime = next(x for x in sd.build_sections(_cfg()) if x["id"] == "regime")
    table = [b for b in regime["blocks"] if b["type"] == "table" and b["header"][0] == "Regime score"][0]
    by_score = {r[0]: r for r in table["rows"]}
    assert by_score["0.40"][1] == "18" and "entry gate" in by_score["0.40"][2]
    assert by_score["0.75"][1] == "30" and "full size" in by_score["0.75"][2]
    assert "no new buys" in by_score["0.20"][2]


def test_live_regime_line_is_added_only_when_given():
    plain = _all_text(sd.build_sections(_cfg()))
    live = _all_text(sd.build_sections(_cfg(), live={"regime_score": 0.62, "dynamic_n": 21, "allow_new": True}))
    assert "Right now" not in plain
    assert "Right now: regime score 0.62" in live.replace("**", "") and "21" in live


def test_disabled_filters_are_described_as_off():
    text = _all_text(sd.build_sections(_cfg(min_cmp=0, min_market_cap=0, min_turnover=0,
                                            circuit_filter_enabled=False, eq_series_filter=False)))
    assert "Off" in text and "Rs 0" not in text


# ── drift guards: the fixed numbers quoted in the text must still be what the code uses ──────────────

def test_regime_weights_in_the_text_match_the_code():
    w = ml.DEFAULT_SIGNAL_WEIGHTS
    regime = next(x for x in sd.build_sections(_cfg()) if x["id"] == "regime")
    formula = next(b["text"] for b in regime["blocks"] if b["type"] == "formula")
    for key, label in (("ema50_breadth", "EMA50_breadth"), ("ema_trend_breadth", "EMA_trend_breadth"),
                       ("breadth", "52H_breadth"), ("momentum", "momentum_breadth")):
        assert re.search(rf"{w[key]:.2f} x {label}", formula), (key, formula)
    src = (SHARPE_DIR / "Sharpe.py").read_text(encoding="utf-8")
    for key, val in w.items():                                          # Sharpe.py keeps its own copy
        assert re.search(rf'"{key}":\s*{val}\b', src), key


def test_fixed_parameters_in_the_text_match_sharpe_py():
    src = (SHARPE_DIR / "Sharpe.py").read_text(encoding="utf-8")
    assert re.search(r"RFR_ANNUAL\s*=\s*0\.07\b", src)
    assert re.search(r"MIN_HOLD_DAYS\s*=\s*28\b", src)
    assert re.search(r"LIQUID_YIELD_PA\s*=\s*0\.06\b", src)
    assert re.search(r'SHARPE_WINDOWS\s*=\s*\{"12M": 252, "9M": 189, "6M": 126, "3M": 63\}', src)
    assert "pct52h_val < -25" in src and "PCT_FROM_52H >= -25" in (SHARPE_DIR / "momentum_lib.py").read_text(encoding="utf-8")
    text = _all_text(sd.build_sections(_cfg()))
    assert "7% a year" in text and "28 calendar days" in text and "6% a year" in text
    assert "252, 189, 126, 63" in text


# ── renderers ────────────────────────────────────────────────────────────────────────────────────────

def test_markdown_is_safe_for_streamlit():
    for s in sd.build_sections(_cfg(), live={"regime_score": 0.5, "dynamic_n": 17, "allow_new": True}):
        md = sd.section_markdown(s)
        assert "$" not in md                                            # st.markdown would typeset LaTeX
        for b in s["blocks"]:
            if b["type"] == "table":
                lines = sd.block_markdown(b).splitlines()
                assert len(lines) == len(b["rows"]) + 2
                assert len({ln.count("|") for ln in lines}) == 1       # no stray pipes breaking a row
                assert all(len(r) == len(b["header"]) for r in b["rows"])
            if b["type"] == "formula":
                assert sd.block_markdown(b).startswith("```text\n")


def test_inline_html_escapes_then_formats():
    assert sd.inline_html("**Bold** and `x < y` & <b>") == "<strong>Bold</strong> and <code>x &lt; y</code> &amp; &lt;b&gt;"


# ── webapp ───────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def client():
    return create_app().test_client()


def test_page_renders_every_section_with_a_nav_link(client):
    r = client.get("/description")
    assert r.status_code == 200
    html = r.data.decode()
    for s in sd.build_sections(_cfg()):
        assert f'id="{s["id"]}"' in html and s["title"].replace("&", "&amp;") in html
    assert re.search(r'<a href="/description" class="active">Description</a>', html)
    assert 'class="desc-table"' in html and 'class="data-table desc-table"' not in html   # not click-sortable
    assert "&lt;script" not in html and "<script>alert" not in html


def test_every_other_page_links_to_the_description_tab(client):
    html = client.get("/rankings/full").data.decode()
    assert re.search(r'<a href="/description" class="">Description</a>', html)


# ── streamlit dashboards ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,label", [("sharpe_dashboard_dhan.py", '"Description"'),
                                        ("sharpe_dashboard.py", '"📖 Description"')])
def test_streamlit_dashboards_have_the_tab(name, label):
    src = (SHARPE_DIR / name).read_text(encoding="utf-8")
    assert "import strategy_description as sd" in src
    assert f'"Co-relation Matrix", {label}]' in src or f'Co-relation Matrix", {label}]' in src
    assert "tab_desc" in src and "sd.build_sections(" in src and "sd.section_markdown(" in src
    assert src.index("with tab_desc:") < src.index("# ── ACTIONS")
