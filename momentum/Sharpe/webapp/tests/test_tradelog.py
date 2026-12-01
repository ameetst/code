"""
Tradelog & MTM tests.

Two layers, deliberately:
  1. Pure core.tradelog logic (validate_tradelog_integrity, calculate_holdings_and_pnl,
     save_tradelog/sync_to_positions_ledger against a tmp_path) -- fast, no real data.
  2. HTTP routes against the live N750 data -- read-only, since settings.DATA_DIR is a
     plain constant bound by value in several core modules at import time (not a live
     `settings.DATA_DIR` reference), so redirecting it mid-test-run would mean
     monkeypatching each of those modules individually. That's worth doing before
     flipping SHARPE_READ_ONLY=0 for real, but isn't needed to prove the read-only
     guard itself, which is what layer 2 checks here.
"""
import io
import json

import pytest

from webapp import settings
from webapp.app import create_app
from webapp.core import tradelog


# ── Layer 1: pure logic, no disk ──────────────────────────────────────────────

def _tx(ticker, action, qty, price, date, tx_id=None):
    return {"id": tx_id or f"{ticker}-{date}-{action}", "date": date,
            "timestamp": f"{date}T00:00:00", "ticker": ticker, "action": action,
            "quantity": qty, "price": price}


def test_validate_tradelog_integrity_accepts_valid_sequence():
    txs = [_tx("FOO", "BUY", 10, 100.0, "2026-01-01"), _tx("FOO", "SELL", 5, 110.0, "2026-01-05")]
    is_valid, err = tradelog.validate_tradelog_integrity(txs)
    assert is_valid and err == ""


def test_validate_tradelog_integrity_rejects_oversell():
    txs = [_tx("FOO", "BUY", 10, 100.0, "2026-01-01"), _tx("FOO", "SELL", 15, 110.0, "2026-01-05")]
    is_valid, err = tradelog.validate_tradelog_integrity(txs)
    assert not is_valid
    assert "FOO" in err and "exceeds" in err


def test_calculate_holdings_and_pnl_average_cost_and_realized_pnl():
    txs = [
        _tx("FOO", "BUY", 10, 100.0, "2026-01-01"),
        _tx("FOO", "BUY", 10, 120.0, "2026-01-02"),   # avg cost now 110
        _tx("FOO", "SELL", 5, 130.0, "2026-01-03"),   # realises 5 * (130-110) = 100
    ]
    result = tradelog.calculate_holdings_and_pnl(txs, latest_prices={"FOO": 150.0})
    assert result["realized_pnl"] == pytest.approx(100.0)
    h = result["active_holdings"]["FOO"]
    assert h["qty"] == pytest.approx(15.0)
    assert h["avg_price"] == pytest.approx(110.0)
    metrics = result["holdings_metrics"][0]
    assert metrics["Current Price"] == 150.0
    assert metrics["Unrealized PnL"] == pytest.approx(15 * (150.0 - 110.0))


def test_calculate_holdings_and_pnl_full_sell_closes_position():
    txs = [_tx("FOO", "BUY", 10, 100.0, "2026-01-01"), _tx("FOO", "SELL", 10, 120.0, "2026-01-02")]
    result = tradelog.calculate_holdings_and_pnl(txs)
    assert result["active_holdings"] == {}
    assert result["realized_pnl"] == pytest.approx(200.0)


def test_save_and_load_tradelog_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(tradelog, "DATA_DIR", tmp_path)
    txs = [_tx("FOO", "BUY", 10, 100.0, "2026-01-01")]
    tradelog.save_tradelog("TESTUNIV", txs)
    assert (tmp_path / "TESTUNIV_tradelog.json").exists()
    assert tradelog.load_tradelog("TESTUNIV") == txs
    # a second save must back up the first version, not clobber silently
    tradelog.save_tradelog("TESTUNIV", txs + [_tx("FOO", "SELL", 5, 110.0, "2026-01-02")])
    assert json.loads((tmp_path / "TESTUNIV_tradelog.bak").read_text()) == txs


def test_export_to_xlsx_bytes_contains_all_rows_chronologically():
    import openpyxl

    txs = [
        _tx("FOO", "SELL", 5, 130.0, "2026-01-03"),   # deliberately out of order
        _tx("FOO", "BUY", 10, 100.0, "2026-01-01"),
        _tx("BAR", "BUY", 3, 50.0, "2026-01-02"),
    ]
    xlsx_bytes = tradelog.export_to_xlsx_bytes(txs)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0] == ("Date", "Ticker", "Action", "Quantity", "Price", "Total Value")
    # chronological (oldest first), not the input order
    assert [r[0] for r in rows[1:]] == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert rows[1] == ("2026-01-01", "FOO", "BUY", 10.0, 100.0, 1000.0)
    assert rows[3] == ("2026-01-03", "FOO", "SELL", 5.0, 130.0, 650.0)


def test_sync_to_positions_ledger_writes_only_open_positions(tmp_path):
    active_holdings = {
        "FOO": {"qty": 15.0, "avg_price": 110.0, "first_buy_date": None, "total_cost": 1650.0},
    }
    ledger_path = tmp_path / "TESTUNIV_positions_ledger.json"
    tradelog.sync_to_positions_ledger(ledger_path, active_holdings)
    written = json.loads(ledger_path.read_text())
    assert set(written) == {"FOO"}
    assert written["FOO"]["qty"] == 15.0
    assert written["FOO"]["entry_price"] == 110.0


# ── Layer 2: HTTP routes against live data, read-only guard ──────────────────

@pytest.fixture(scope="module")
def client():
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        yield c


def test_tradelog_page_has_no_holdings_section_any_more(client):
    html = client.get("/tradelog").data.decode()
    assert "<h2>Tradelog</h2>" in html
    assert "Log New Transaction" in html and "Transaction History" in html
    assert "Active Holdings" not in html and "Total Invested" not in html
    assert "Refresh Live Market Prices" not in html


def test_dashboard_lists_the_held_tickers_matching_core_calc(client):
    from webapp.core import config_store, rankings

    cfg = config_store.load_config()
    bundle = rankings.get_bundle(cfg)
    universe = config_store.universe_name(config_store.resolve_file(cfg))
    tl = tradelog.load_tradelog(universe)
    pnl = tradelog.calculate_holdings_and_pnl(tl, bundle.latest_prices)

    r = client.get("/")
    assert r.status_code == 200
    html = r.data.decode()
    assert "Active Holdings" in html and "Total Invested (Rs)" in html
    for h in pnl["holdings_metrics"]:
        assert f"<td>{h['Ticker']}</td>" in html
    assert f'data-href="/tradelog?ticker={pnl["holdings_metrics"][0]["Ticker"]}&amp;' in html


def test_tradelog_form_prefills_from_query_params(client):
    from webapp.core import config_store, rankings
    bundle = rankings.get_bundle(config_store.load_config())
    ticker = bundle.prices_df.index[0]

    html = client.get(f"/tradelog?ticker={ticker}&qty=42&price=99.5").data.decode()
    assert f'value="{ticker}" selected' in html
    assert 'value="42"' in html
    assert 'value="99.5"' in html


def test_active_holdings_shows_current_weight_that_sums_to_100(client):
    import re
    html = client.get("/").data.decode()
    assert "<th>Curr. Wt %</th>" in html
    table = html.split("Active Holdings")[1].split("</table>")[0]
    weights = [float(w) for w in re.findall(r"<td>(\d+\.\d\d)%</td>", table)]
    # Unrealized PnL % cells also match the pattern only when positive and unsigned -- they carry a
    # sign ("%+.2f"), so the unsigned 2-decimal cells here are exactly the weight column.
    assert weights and abs(sum(weights) - 100.0) < 0.1 * len(weights)


def test_log_new_transaction_defaults_quantity_and_price_to_zero(client):
    html = client.get("/tradelog").data.decode()
    assert 'name="quantity" min="1" step="1" value="0"' in html
    assert 'name="price" min="0.01" step="0.01" value="0"' in html


def test_add_result_message_renders_inside_the_form_section(client):
    """The page re-renders after Record Transaction; the message must sit under 'Log New Transaction'
    (where the viewport is kept), not in the banner at the top of the page."""
    assert settings.READ_ONLY is True   # tests never write; the read-only rejection uses the same path
    html = client.post("/tradelog/add", data={"ticker": "NOPE", "action": "BUY", "quantity": "1",
                                              "price": "1.0"}).data.decode()
    assert html.count("read-only right now") == 1
    assert html.index("Log New Transaction") < html.index("read-only right now")


@pytest.mark.parametrize("path,method", [
    ("/tradelog/add", "post"),
    ("/tradelog/delete", "post"),
])
def test_mutating_routes_are_blocked_read_only_and_touch_nothing(client, path, method):
    assert settings.READ_ONLY is True  # sanity: this test is meaningless otherwise
    watched = list(settings.DATA_DIR.glob("*.json")) + list(settings.DATA_DIR.glob("*.bak"))
    before = {p: p.stat().st_mtime_ns for p in watched}

    r = getattr(client, method)(path, data={"ticker": "AAA", "action": "BUY",
                                             "quantity": "1", "price": "1.0", "tx_id": "x"})
    assert r.status_code == 200  # not 403 -- HTMX must be able to swap this in
    assert "read-only" in r.data.decode().lower()

    after = {p: p.stat().st_mtime_ns for p in watched}
    assert before == after


def test_edit_route_is_blocked_read_only_for_a_real_transaction(client):
    from webapp.core import config_store
    universe = config_store.universe_name(config_store.resolve_file(config_store.load_config()))
    tl = tradelog.load_tradelog(universe)
    if not tl:
        pytest.skip("no transactions in the live tradelog to edit")

    watched = list(settings.DATA_DIR.glob("*.json")) + list(settings.DATA_DIR.glob("*.bak"))
    before = {p: p.stat().st_mtime_ns for p in watched}

    r = client.post(f"/tradelog/edit/{tl[0]['id']}", data={"quantity": "1", "price": "1.0"})
    assert r.status_code == 200
    assert "read-only" in r.data.decode().lower()

    after = {p: p.stat().st_mtime_ns for p in watched}
    assert before == after


def test_edit_form_shows_the_requested_transaction(client):
    from webapp.core import config_store
    universe = config_store.universe_name(config_store.resolve_file(config_store.load_config()))
    tl = tradelog.load_tradelog(universe)
    if not tl:
        pytest.skip("no transactions in the live tradelog")

    tx = tl[0]
    html = client.get(f"/tradelog/edit-form/{tx['id']}").data.decode()
    assert tx["ticker"] in html
    assert f'value="{tx["quantity"]}"' in html


# ── Refresh Live Market Prices ────────────────────────────────────────────────

def test_effective_prices_merges_cached_live_prices_over_the_workbook_price(monkeypatch):
    from webapp.blueprints.tradelog import _effective_prices
    from webapp.core import dhan_client, rankings

    bundle = rankings.Bundle(
        prices_df=None, result=None, regime_score=0.0, regime_detail={}, dates=[],
        latest_prices={"FOO": 100.0, "BAR": 200.0},
    )
    monkeypatch.setattr(dhan_client, "_live_price_cache",
                         {"value": {"prices": {"FOO": 111.0}, "source": "Dhan", "unmatched": []}})
    merged = _effective_prices(bundle)
    assert merged == {"FOO": 111.0, "BAR": 200.0}  # FOO overridden, BAR untouched


def test_effective_prices_ignores_a_cached_ticker_not_in_the_workbook(monkeypatch):
    from webapp.blueprints.tradelog import _effective_prices
    from webapp.core import dhan_client, rankings

    bundle = rankings.Bundle(
        prices_df=None, result=None, regime_score=0.0, regime_detail={}, dates=[],
        latest_prices={"FOO": 100.0},
    )
    monkeypatch.setattr(dhan_client, "_live_price_cache",
                         {"value": {"prices": {"DELISTED": 5.0}, "source": "Dhan", "unmatched": []}})
    assert _effective_prices(bundle) == {"FOO": 100.0}


def test_refresh_live_prices_returns_a_value_or_gracefully_fails():
    """Live smoke check (Dhan then Yahoo Finance fallback), same pattern as get_live_vix
    -- never raises, and a successful fetch populates the cache."""
    from webapp.core import dhan_client

    result = dhan_client.refresh_live_prices(["RELIANCE"])
    assert set(result) == {"prices", "source", "unmatched"}
    if result["prices"]:
        assert result["source"] in ("Dhan", "Yahoo Finance")
        assert dhan_client.get_cached_live_prices() == result
    else:
        assert result["source"] is None


def test_refresh_prices_route_renders_and_is_not_gated_by_read_only(client):
    """Not a write route (no file touched), so it must work even while READ_ONLY."""
    assert settings.READ_ONLY is True
    watched = list(settings.DATA_DIR.glob("*.json")) + list(settings.DATA_DIR.glob("*.bak"))
    before = {p: p.stat().st_mtime_ns for p in watched}

    r = client.post("/dashboard/refresh-prices")
    assert r.status_code == 200
    html = r.data.decode()
    # The page always shows a static "submitting will show why it's blocked" caption on
    # the trade form regardless of this route; what must NOT appear is the actual
    # write-guard banner text used by add/edit/delete when they're blocked.
    assert "webapp is read-only right now" not in html.lower()

    after = {p: p.stat().st_mtime_ns for p in watched}
    assert before == after  # a live price fetch never touches a data file


def test_export_route_returns_an_xlsx_attachment_not_gated_by_read_only(client):
    """Read-only export (no file write), so it must work even while READ_ONLY."""
    assert settings.READ_ONLY is True
    r = client.get("/tradelog/export")
    assert r.status_code == 200
    assert r.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    disposition = r.headers.get("Content-Disposition", "")
    assert "attachment" in disposition
    assert "_tradelog.xlsx" in disposition

    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    ws = wb.active
    header = next(ws.iter_rows(values_only=True))
    assert header == ("Date", "Ticker", "Action", "Quantity", "Price", "Total Value")


def test_download_excel_link_is_in_the_page_when_history_exists(client):
    from webapp.core import config_store
    universe = config_store.universe_name(config_store.resolve_file(config_store.load_config()))
    if not tradelog.load_tradelog(universe):
        pytest.skip("no transactions in the live tradelog")

    html = client.get("/tradelog").data.decode()
    assert 'href="/tradelog/export"' in html
    assert "Download Excel" in html


def test_refresh_prices_button_is_on_the_dashboard(client):
    html = client.get("/").data.decode()
    assert "Refresh Live Market Prices" in html
    assert 'hx-post="/dashboard/refresh-prices"' in html


def test_cached_live_price_overrides_the_dashboard_holdings_price(client, monkeypatch):
    """One refresh button, effect visible everywhere (the workbook's last close is overridden)."""
    from webapp.core import config_store, dhan_client, rankings

    cfg = config_store.load_config()
    bundle = rankings.get_bundle(cfg)
    universe = config_store.universe_name(config_store.resolve_file(cfg))
    held = tradelog.calculate_holdings_and_pnl(tradelog.load_tradelog(universe), bundle.latest_prices)["holdings_metrics"]
    if not held:
        pytest.skip("no open positions in the live tradelog")
    ticker = held[0]["Ticker"]
    fake_price = round(bundle.latest_prices.get(ticker, 100.0) * 2 + 1, 2)  # unmistakably not the real price

    monkeypatch.setattr(dhan_client, "_live_price_cache",
                         {"value": {"prices": {ticker: fake_price}, "source": "Dhan", "unmatched": []}})

    html = client.get("/").data.decode()
    assert f"Rs {fake_price:,.2f}" in html
    assert "Live prices last refreshed" not in html     # no "refreshed from <source>" label any more


def _all_positions_html(client):
    html = client.get("/actions").data.decode()
    return html.split("<h3>All Positions</h3>")[0], html.split("<h3>All Positions</h3>")[1].split("</table>")[0]


def test_actions_monitor_has_a_sell_link_per_position_red_only_on_exit_rows(client):
    import re
    from webapp.core import actions, config_store
    cfg = config_store.load_config()
    ledger = actions.current_holdings(config_store.universe_name(config_store.resolve_file(cfg)))
    before, table = _all_positions_html(client)
    links = re.findall(r'<a class="(btn-sell[^"]*)" href="(/actions/sell/[^"]+)"', table)
    assert len(links) == len(ledger)                                  # one Sell per position
    assert "btn-sell" not in before                                   # not on the Exits / Entries tables
    # red (btn-sell-exit) exactly on the rows whose trigger is an exit
    rows = re.findall(r'<tr class="([^"]*)">(.*?)</tr>', table, re.S)
    for row_class, body in rows:
        exit_row = row_class in ("row-sell-immediate", "row-sell")
        assert ("btn-sell-exit" in body) == exit_row, (row_class, body[:80])


@pytest.fixture
def fake_live(monkeypatch):
    from webapp.core import dhan_client
    calls = []

    def fake(ticker, price=123.45, source="Dhan"):
        calls.append(ticker)
        return {"price": price, "source": source}
    monkeypatch.setattr(dhan_client, "refresh_one_live_price", lambda t: fake(t))
    return calls


def _first_sell_path(client):
    import re
    _, table = _all_positions_html(client)
    return re.search(r'href="(/actions/sell/[^"]+)"', table).group(1)


def test_sell_fetches_the_live_price_and_prefills_a_sell(client, fake_live):
    import re
    path = _first_sell_path(client)
    ticker = path.rsplit("/", 1)[1]
    r = client.get(path)
    assert r.status_code == 302 and fake_live == [ticker]
    loc = r.headers["Location"]
    assert loc.startswith("/tradelog?") and "action=SELL" in loc and "price=123.45" in loc and "price_src=Dhan" in loc
    page = client.get(loc).data.decode()
    assert f'value="{ticker}" selected' in page
    assert 'value="SELL" selected' in page and 'value="BUY" selected' not in page
    assert 'name="price" min="0.01" step="0.01" value="123.45"' in page
    qty = re.search(r"qty=(\d+)", loc).group(1)
    assert f'name="quantity" min="1" step="1" value="{qty}"' in page
    assert "live Dhan price" in page


def test_sell_falls_back_to_the_last_price_when_no_live_price(client, monkeypatch):
    from webapp.core import dhan_client
    monkeypatch.setattr(dhan_client, "refresh_one_live_price", lambda t: {"price": None, "source": None})
    loc = client.get(_first_sell_path(client)).headers["Location"]
    assert "price_src=close" in loc and "action=SELL" in loc
    assert "Live price unavailable" in client.get(loc).data.decode()


def test_sell_for_a_ticker_that_is_not_held_is_404(client, fake_live):
    assert client.get("/actions/sell/NOTHELD123").status_code == 404 and fake_live == []


def test_refresh_one_live_price_merges_into_the_cache(monkeypatch):
    from webapp.core import dhan_client
    monkeypatch.setattr(dhan_client, "_live_price_cache",
                        {"value": {"prices": {"AAA": 10.0, "BBB": 20.0}, "source": "Dhan", "unmatched": []}})
    monkeypatch.setattr(dhan_client, "refresh_live_prices",
                        lambda tk: _store(dhan_client, {"prices": {"BBB": 25.0}, "source": "Dhan", "unmatched": []}))
    out = dhan_client.refresh_one_live_price("BBB")
    assert out == {"price": 25.0, "source": "Dhan"}
    assert dhan_client.get_cached_live_prices()["prices"] == {"AAA": 10.0, "BBB": 25.0}   # AAA kept
    monkeypatch.setattr(dhan_client, "refresh_live_prices",
                        lambda tk: {"prices": {}, "source": None, "unmatched": ["BBB"]})
    assert dhan_client.refresh_one_live_price("BBB") == {"price": None, "source": None}


def _store(mod, result):
    mod._live_price_cache["value"] = result      # what the real refresh_live_prices does on success
    return result


def test_trade_form_defaults_to_buy_without_an_action_param(client):
    page = client.get("/tradelog").data.decode()
    assert 'value="BUY" selected' in page and 'value="SELL" selected' not in page
    assert 'value="BUY" selected' in client.get("/tradelog?action=bogus").data.decode()


# ── Buy button on New Entry Candidates ───────────────────────────────────────────────────────────────

def _entry_table(client):
    html = client.get("/actions").data.decode()
    if "New Entry Candidates" not in html:
        return None
    return html.split("New Entry Candidates")[1].split("</table>")[0]


def test_new_entry_candidates_have_a_green_buy_link_per_row(client):
    import re
    table = _entry_table(client)
    if table is None:
        pytest.skip("no entry candidates right now")
    rows = re.findall(r"<tr class=\"row-regime\">(.*?)</tr>", table, re.S)
    assert rows and all('class="btn-buy" href="/actions/buy/' in r for r in rows)
    assert "btn-sell" not in table


def _first_buy(client):
    import re
    table = _entry_table(client)
    if table is None:
        pytest.skip("no entry candidates right now")
    path = re.search(r'href="(/actions/buy/[^"]+)"', table).group(1)
    inv = int(re.search(r"Rs ([\d,]+)</td>\s*<td>[\d,]+</td>", re.findall(r"<tr class=\"row-regime\">.*?</tr>", table, re.S)[0]).group(1).replace(",", ""))
    return path, inv


def test_buy_converts_the_suggested_amount_at_the_live_price(client, fake_live):
    import re
    path, inv = _first_buy(client)
    ticker = path.rsplit("/", 1)[1]
    r = client.get(path)
    assert r.status_code == 302 and fake_live == [ticker]
    loc = r.headers["Location"]
    assert "action=BUY" in loc and "price=123.45" in loc and "price_src=Dhan" in loc
    assert f"qty={int(inv // 123.45)}" in loc                       # amount / live price, rounded down
    page = client.get(loc).data.decode()
    assert f'value="{ticker}" selected' in page and 'value="BUY" selected' in page
    assert "live Dhan price" in page


def test_buy_falls_back_to_the_table_quantity_without_a_live_price(client, monkeypatch):
    import re
    from webapp.core import dhan_client
    monkeypatch.setattr(dhan_client, "refresh_one_live_price", lambda t: {"price": None, "source": None})
    path, _ = _first_buy(client)
    table_qty = re.search(r"<td>([\d,]+)</td>\s*<td>[^<]*</td>\s*<td><a class=\"btn-buy\"", _entry_table(client)).group(1).replace(",", "")
    loc = client.get(path).headers["Location"]
    assert "price_src=close" in loc and f"qty={table_qty}" in loc and "action=BUY" in loc


def test_buy_for_a_ticker_that_is_not_a_candidate_is_404(client, fake_live):
    assert client.get("/actions/buy/NOTACANDIDATE1").status_code == 404 and fake_live == []
    # a name already held is not an entry candidate either
    import re
    _, table = _all_positions_html(client)
    held = re.search(r'/actions/sell/([^"]+)"', table).group(1)
    assert client.get(f"/actions/buy/{held}").status_code == 404 and fake_live == []
