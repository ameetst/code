"""
sharpe_dashboard_dhan.py
========================
Sharpe Momentum Strategy — Streamlit Dashboard (v3 — Dynamic Regime Engine)
Dhan-integrated variant of sharpe_dashboard.py.

This is a copy of sharpe_dashboard.py with its live/on-demand data calls
(as opposed to the historical DATA/VOLUME sheet, which is already
Dhan-sourced upstream by update_stock_price_dhan.py and needs no changes
here) migrated from yfinance to the Dhan v2 Market Quote API where
practical:

  - Live Market Prices refresh (Tradelog & MTM tab): now tries Dhan's
    batched /marketfeed/ltp via dhandata.resolve_and_get_ltp() first,
    falling back to the original yfinance per-ticker thread pool if Dhan
    is unavailable/unconfigured or the call fails for any reason.
  - Live India VIX (Regime Score Breakdown expander): now tries Dhan's
    IDX_I "INDIA VIX" index (confirmed present in api-scrip-master-detailed.csv,
    SECURITY_ID 21, SEGMENT "I") via dhandata.get_index_ltp(), falling
    back to yfinance's ^INDIAVIX on any failure. Confirmed working live
    in production (2026-08-24) -- the source caption next to the metric
    read "Dhan".
  - Yahoo Finance Market Cap View (optional, opt-in expander): left on
    yfinance intentionally -- Dhan (a broker API) doesn't expose
    fundamental/market-cap data, so there's nothing to swap it to.

Run:  streamlit run sharpe_dashboard_dhan.py
"""
import sys, json, datetime, uuid, shutil, tempfile, io, html
from pathlib import Path
import streamlit as st
import pandas as pd
import numpy as np
import altair as alt
import yfinance as yf
import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from concurrent.futures import ThreadPoolExecutor

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import momentum_lib as ml
import equity_chart
import corr_matrix
import strategy_description as sd

# ── DHAN INTEGRATION ────────────────────────────────────────────────────────
# dhan_datahq lives as a sibling checkout under the same Github root:
#   Github/code/momentum/Sharpe/sharpe_dashboard_dhan.py   (this file)
#   Github/dhan_datahq/dhandata/                           (shared library)
# Falls back gracefully (DHAN_AVAILABLE = False) if dhandata isn't
# installed/importable yet, or its token cache isn't set up -- every
# call site below checks this flag and degrades to the original
# yfinance path rather than crashing the dashboard.
DHAN_DIR = SCRIPT_DIR.parent.parent.parent / "dhan_datahq"
if str(DHAN_DIR) not in sys.path:
    sys.path.insert(0, str(DHAN_DIR))
try:
    import dhandata as dh
    DHAN_AVAILABLE = True
    _dhan_import_error = None
except Exception as _dhan_import_err:
    dh = None
    DHAN_AVAILABLE = False
    _dhan_import_error = str(_dhan_import_err)

# ── PAGE CONFIG ───────────────────────────────────────────────────────────────
st.set_page_config(page_title="Sharpe Momentum", page_icon="📊",
                   layout="wide", initial_sidebar_state="expanded")

from theme import inject_theme
inject_theme()
st.markdown("<style>#MainMenu {visibility:hidden;} footer {visibility:hidden;}</style>",
            unsafe_allow_html=True)

# ── TRADELOG & MTM HELPERS ───────────────────────────────────────────────────
def safe_write_json(path, data):
    """Atomic JSON write: write to .tmp, backup existing to .bak, rename .tmp → target."""
    path = Path(path)
    tmp_path = path.with_suffix(".tmp")
    bak_path = path.with_suffix(".bak")
    try:
        with open(tmp_path, "w") as f:
            json.dump(data, f, indent=2)
        if path.exists():
            shutil.copy2(path, bak_path)
        shutil.move(str(tmp_path), str(path))
    except Exception as e:
        # Clean up tmp file on failure
        if tmp_path.exists():
            tmp_path.unlink()
        raise e

@st.cache_data(ttl=3600)
def get_live_vix():
    """Fetch live India VIX value, cached for 1 hour.

    Tries Dhan's IDX_I "INDIA VIX" index quote first (SECURITY_ID 21 in
    api-scrip-master-detailed.csv, SEGMENT "I" -- confirmed present, and
    confirmed working live in production 2026-08-24). Falls back to
    yfinance's ^INDIAVIX on any failure (Dhan not configured, network
    error, etc.) so this never blocks the dashboard over a live-quote
    hiccup.

    Returns (value, source) -- value is float or None; source is
    "Dhan" / "Yahoo Finance" / None (both failed), so the UI can show
    which one actually produced the number.
    """
    if DHAN_AVAILABLE:
        try:
            vix = dh.get_index_ltp("INDIA VIX")
            if vix is not None:
                return float(vix), "Dhan"
        except Exception:
            pass  # fall through to yfinance below

    try:
        data = yf.Ticker('^INDIAVIX').history(period='1d')
        if not data.empty:
            return float(data['Close'].iloc[-1]), "Yahoo Finance"
    except Exception:
        pass
    return None, None

def compute_ad_ratio(prices_df):
    """Calculate 1-Day Advance/Decline ratio.

    Uses each stock's own last two VALID closes (dropna() first) rather than
    the raw last two columns — a freshly appended date column whose closes
    haven't been pulled in yet would otherwise make every stock's "1-day"
    return NaN, driving adv=dec=0 and the ratio to a misleading `inf`
    instead of the genuine "no data yet" case.
    """
    if len(prices_df.columns) < 2:
        return 0, 0, None
    rets = []
    for ticker in prices_df.index:
        px = prices_df.loc[ticker].dropna()
        if len(px) < 2:
            continue
        rets.append(px.iloc[-1] - px.iloc[-2])
    if not rets:
        return 0, 0, None
    rets = pd.Series(rets)
    adv = int((rets > 0).sum())
    dec = int((rets < 0).sum())
    if adv == 0 and dec == 0:
        return adv, dec, None
    ratio = adv / dec if dec > 0 else float('inf')
    return adv, dec, ratio

@st.cache_data(ttl=86400)
def compute_cap_tier_momentum(prices_df, stock_tickers):
    """Calculate the % of stocks with positive 63-day momentum per cap tier. Cached 24h.
    Uses Yahoo Finance for live market cap classification (slow, ~15s)."""
    mom_63 = {}
    for t in stock_tickers:
        px = prices_df.loc[t].dropna()
        if len(px) >= 63:
            ret = (px.iloc[-1] / px.iloc[-63]) - 1.0
            mom_63[t] = ret
        else:
            mom_63[t] = np.nan
            
    def fetch_mcap(ticker):
        try:
            info = yf.Ticker(f"{ticker}.NS").fast_info
            return ticker, info.market_cap
        except:
            try:
                info = yf.Ticker(f"{ticker}.BO").fast_info
                return ticker, info.market_cap
            except:
                return ticker, 0
                
    market_caps = {}
    with ThreadPoolExecutor(max_workers=30) as exe:
        results = exe.map(fetch_mcap, stock_tickers)
        for t, mcap in results:
            market_caps[t] = mcap
            
    df = pd.DataFrame({"MOM_63": pd.Series(mom_63), "MCAP": pd.Series(market_caps)})
    df = df[df["MCAP"] > 0]
    df = df.sort_values("MCAP", ascending=False)
    df["Rank"] = range(1, len(df) + 1)
    
    def get_tier(rank):
        if rank <= 100: return "Large Cap (1-100)"
        if rank <= 250: return "Mid Cap (101-250)"
        if rank <= 500: return "Small Cap (251-500)"
        return "Micro Cap (501+)"
        
    df["Cap Tier"] = df["Rank"].map(get_tier)
    df["Is_Positive"] = df["MOM_63"] > 0
    
    summary = df.groupby("Cap Tier")["Is_Positive"].agg(["count", "sum"])
    summary["% Positive"] = (summary["sum"] / summary["count"] * 100).round(1)
    summary = summary.rename(columns={"count": "Total Stocks", "sum": "Positive Mom Stocks"})
    
    order = ["Large Cap (1-100)", "Mid Cap (101-250)", "Small Cap (251-500)", "Micro Cap (501+)"]
    summary = summary.reindex(order).dropna()
    return summary


@st.cache_data
def load_stockdb():
    """Load stock cap classification from STOCKDB.csv. Fast — no network call needed."""
    stockdb_path = SCRIPT_DIR / "STOCKDB.csv"
    if not stockdb_path.exists():
        return {}
    df = pd.read_csv(stockdb_path)
    return dict(zip(df["SYMBOL"].str.strip(), df["MARKETCAP"].str.strip()))


def compute_cap_tier_dual(result_df, prices_df, stock_tickers, stockdb):
    """
    Compute dual market cap momentum breakdown using STOCKDB classification.
    Signal 1: 63-day raw price return > 0%  (existing metric)
    Signal 2: 21-day raw price return > 0%  (shorter window, same construction)
    Returns a DataFrame with both signals and delta per cap tier.
    """
    CAP_ORDER   = ["LARGECAP", "MIDCAP", "SMALLCAP", "MICROCAP"]
    CAP_LABELS  = {
        "LARGECAP":  "Large Cap",
        "MIDCAP":    "Mid Cap",
        "SMALLCAP":  "Small Cap",
        "MICROCAP":  "Micro Cap",
    }
    records = []
    for t in stock_tickers:
        tier = stockdb.get(t)
        if tier is None:
            continue
        # 63-day raw return
        px     = prices_df.loc[t].dropna()
        ret_63 = float(px.iloc[-1] / px.iloc[-63] - 1.0) if len(px) >= 63 else np.nan
        # 21-day raw return (same construction as the 63-day signal; <21 prices -> not positive)
        ret_21 = float(px.iloc[-1] / px.iloc[-21] - 1.0) if len(px) >= 21 else np.nan
        records.append({
            "Ticker":         t,
            "Cap_Tier":       tier,
            "Ret_63_Pos":     (ret_63 > 0)  if pd.notna(ret_63) else False,
            "Ret_21_Pos":     (ret_21 > 0)  if pd.notna(ret_21) else False,
        })

    df   = pd.DataFrame(records)
    rows = []
    for tier in CAP_ORDER:
        sub = df[df["Cap_Tier"] == tier]
        if sub.empty:
            continue
        total      = len(sub)
        ret_pos    = int(sub["Ret_63_Pos"].sum())
        ret21_pos  = int(sub["Ret_21_Pos"].sum())
        delta      = ret21_pos - ret_pos
        rows.append({
            "Cap Tier":            CAP_LABELS.get(tier, tier),
            "Total":               total,
            "63D Ret +ve":         ret_pos,
            "63D Ret % +ve":       round(ret_pos    / total * 100, 1),
            "21D Ret +ve":         ret21_pos,
            "21D Ret % +ve":       round(ret21_pos / total * 100, 1),
            "Delta (21D-63D)":     delta,
        })
    return pd.DataFrame(rows)


def validate_tradelog_integrity(transactions):
    """Replay all transactions chronologically and check no ticker ever goes negative.
    Returns (is_valid: bool, error_message: str)."""
    try:
        sorted_txs = sorted(transactions, key=lambda x: (x.get("date", ""), x.get("timestamp", "")))
    except Exception:
        sorted_txs = transactions
    holdings = {}
    for tx in sorted_txs:
        ticker = tx["ticker"]
        action = tx["action"].upper()
        qty = float(tx["quantity"])
        current = holdings.get(ticker, 0.0)
        if action == "BUY":
            holdings[ticker] = current + qty
        elif action == "SELL":
            if qty > current + 1e-9:  # small epsilon for float tolerance
                return False, (f"{ticker}: SELL of {qty:.0f} shares exceeds "
                               f"holding of {current:.0f} shares on {tx.get('date', '?')}")
            holdings[ticker] = current - qty
    return True, ""

def load_tradelog(universe_name):
    path = SCRIPT_DIR / f"{universe_name}_tradelog.json"
    if not path.exists():
        try:
            safe_write_json(path, [])
        except Exception as e:
            st.error(f"Error initializing empty tradelog: {e}")
        return []
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception as e:
        st.error(f"Error loading tradelog: {e}")
        # Attempt recovery from .bak
        bak_path = path.with_suffix(".bak")
        if bak_path.exists():
            st.warning("Attempting recovery from backup file...")
            try:
                with open(bak_path, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return []

def save_tradelog(universe_name, tradelog):
    path = SCRIPT_DIR / f"{universe_name}_tradelog.json"
    try:
        safe_write_json(path, tradelog)
    except Exception as e:
        st.error(f"Error saving tradelog: {e}")

# ── CASH LEDGER HELPERS ──────────────────────────────────────────────────────
CASH_ENTRY_TYPES   = ["Deposit", "Withdrawal", "Dividend", "Interest", "Fees/Charges"]
CASH_INFLOW_TYPES  = {"Deposit", "Dividend", "Interest"}
CASH_OUTFLOW_TYPES = {"Withdrawal", "Fees/Charges"}

def load_cash_ledger(universe_name):
    path = SCRIPT_DIR / f"{universe_name}_cash_ledger.json"
    if not path.exists():
        try:
            safe_write_json(path, [])
        except Exception as e:
            st.error(f"Error initializing empty cash ledger: {e}")
        return []
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception as e:
        st.error(f"Error loading cash ledger: {e}")
        bak_path = path.with_suffix(".bak")
        if bak_path.exists():
            st.warning("Attempting recovery from backup file...")
            try:
                with open(bak_path, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return []

def save_cash_ledger(universe_name, cash_ledger):
    path = SCRIPT_DIR / f"{universe_name}_cash_ledger.json"
    try:
        safe_write_json(path, cash_ledger)
    except Exception as e:
        st.error(f"Error saving cash ledger: {e}")

def compute_cash_ledger_summary(cash_ledger, realized_pnl=0.0):
    """Sum inflows/outflows by category. Net Cash Contributed = Total Deposits + Realized
    PnL (from the tradelog's average-cost accounting, same figure shown in Tradelog & MTM's
    Realized PnL box) -- not netted against withdrawals/fees/dividends/interest."""
    totals = {t: 0.0 for t in CASH_ENTRY_TYPES}
    for e in cash_ledger:
        totals[e["type"]] = totals.get(e["type"], 0.0) + float(e["amount"])
    total_in  = totals["Deposit"] + totals["Dividend"] + totals["Interest"]
    total_out = totals["Withdrawal"] + totals["Fees/Charges"]
    return {
        "by_type":   totals,
        "total_in":  total_in,
        "total_out": total_out,
        "net":       totals["Deposit"] + realized_pnl,
    }

def compute_cash_ledger_running_balance(cash_ledger):
    """Replay entries chronologically and return them with a running balance,
    oldest-first."""
    try:
        sorted_entries = sorted(cash_ledger, key=lambda x: (x.get("date", ""), x.get("timestamp", "")))
    except Exception:
        sorted_entries = cash_ledger
    running = 0.0
    out = []
    for e in sorted_entries:
        amt = float(e["amount"])
        running += amt if e["type"] in CASH_INFLOW_TYPES else -amt
        out.append({**e, "balance": running})
    return out

def append_regime_history(universe_name, score, detail):
    """Record today's regime score to a per-universe JSON file.
    One entry per calendar day — if run multiple times, the latest overwrites."""
    path = SCRIPT_DIR / f"{universe_name}_regime_history.json"
    try:
        history = json.load(open(path)) if path.exists() else []
    except Exception:
        history = []

    today_str = datetime.date.today().isoformat()
    entry = {
        "date":      today_str,
        "Composite": round(score, 4),
        "Breadth":   round(detail.get("breadth_score",  0.0), 4),
        "Momentum":  round(detail.get("momentum_score", 0.0), 4),
        "Dynamic N": detail.get("dynamic_n", 0),
    }
    if detail.get("regime_universe", "whole") == "filtered":
        entry["Regime Universe"] = "filtered"   # absent = whole universe (the original definition)

    # Update today's entry if it exists, otherwise append
    for i, h in enumerate(history):
        if h.get("date") == today_str:
            history[i] = entry
            break
    else:
        history.append(entry)

    try:
        safe_write_json(path, history)
    except Exception:
        pass  # Non-critical — never crash the dashboard over history writes

    return history

def get_latest_price(ticker, prices_df):
    if ticker in prices_df.index:
        series = prices_df.loc[ticker].dropna()
        if not series.empty:
            return float(series.iloc[-1])
    return 0.0

def calculate_holdings_and_pnl(transactions, latest_prices=None):
    try:
        sorted_txs = sorted(transactions, key=lambda x: (x.get("date", ""), x.get("timestamp", "")))
    except Exception:
        sorted_txs = transactions

    holdings = {}
    realized_pnl = 0.0
    realized_pnl_by_ticker = {}

    for tx in sorted_txs:
        ticker = tx["ticker"]
        action = tx["action"].upper()
        qty = float(tx["quantity"])
        price = float(tx["price"])
        tx_date = tx.get("date", "")
        if isinstance(tx_date, str):
            try:
                tx_date = datetime.date.fromisoformat(tx_date)
            except Exception:
                tx_date = datetime.date.today()

        if ticker not in holdings:
            holdings[ticker] = {
                "qty": 0.0,
                "avg_price": 0.0,
                "first_buy_date": None,
                "total_cost": 0.0
            }

        h = holdings[ticker]
        t_pnl = realized_pnl_by_ticker.get(ticker, 0.0)

        if action == "BUY":
            if h["qty"] == 0:
                h["first_buy_date"] = tx_date
            h["total_cost"] += qty * price
            h["qty"] += qty
            h["avg_price"] = h["total_cost"] / h["qty"]
        elif action == "SELL":
            if h["qty"] > 0:
                sell_qty = min(qty, h["qty"])
                pnl = sell_qty * (price - h["avg_price"])
                realized_pnl += pnl
                t_pnl += pnl
                h["qty"] -= sell_qty
                h["total_cost"] = h["qty"] * h["avg_price"]
                if h["qty"] == 0:
                    h["avg_price"] = 0.0
                    h["first_buy_date"] = None
            else:
                pass
        
        realized_pnl_by_ticker[ticker] = t_pnl

    active_holdings = {
        ticker: h for ticker, h in holdings.items() if h["qty"] > 0
    }

    unrealized_pnl = 0.0
    holdings_metrics = []
    missing_price_tickers = []
    
    for ticker, h in active_holdings.items():
        curr_price = h["avg_price"]
        if latest_prices is not None:
            px = latest_prices.get(ticker)
            if isinstance(px, (int, float)) and px == px and px > 0:
                curr_price = px
            else:
                # No usable price: value at cost (0 PnL) and report it -- never at 0.0,
                # which would book the whole cost basis as a loss.
                missing_price_tickers.append(ticker)
        
        market_val = h["qty"] * curr_price
        u_pnl = market_val - h["total_cost"]
        unrealized_pnl += u_pnl
        
        u_pnl_pct = (u_pnl / h["total_cost"] * 100) if h["total_cost"] > 0 else 0.0
        
        holdings_metrics.append({
            "Ticker": ticker,
            "Qty": h["qty"],
            "Avg Price": h["avg_price"],
            "Current Price": curr_price,
            "Cost Value": h["total_cost"],
            "Market Value": market_val,
            "Unrealized PnL": u_pnl,
            "Unrealized PnL %": u_pnl_pct,
            "First Buy Date": h["first_buy_date"]
        })

    return {
        "active_holdings": active_holdings,
        "holdings_metrics": holdings_metrics,
        "realized_pnl": realized_pnl,
        "realized_pnl_by_ticker": realized_pnl_by_ticker,
        "unrealized_pnl": unrealized_pnl,
        "missing_price_tickers": missing_price_tickers,
    }

def export_tradelog_to_xlsx_bytes(transactions):
    """Builds an .xlsx workbook of the full transaction history (chronological, oldest
    first) and returns it as raw bytes for st.download_button. Columns match the
    Transaction History & Management table."""
    try:
        sorted_txs = sorted(transactions, key=lambda x: (x.get("date", ""), x.get("timestamp", "")))
    except Exception:
        sorted_txs = transactions

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Transaction History"

    headers = ["Date", "Ticker", "Action", "Quantity", "Price", "Total Value"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for tx in sorted_txs:
        qty = float(tx["quantity"])
        price = float(tx["price"])
        ws.append([tx.get("date", ""), tx.get("ticker", ""), tx.get("action", ""),
                   qty, price, qty * price])

    widths = [12, 14, 8, 10, 12, 14]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

def sync_to_positions_ledger(ledger_path, active_holdings):
    serialisable = {}
    for ticker, h in active_holdings.items():
        if h["qty"] > 0:
            entry_date_str = h["first_buy_date"]
            if isinstance(entry_date_str, (datetime.date, datetime.datetime)):
                entry_date_str = entry_date_str.isoformat()
            
            serialisable[ticker] = {
                "entry_date": entry_date_str,
                "entry_price": float(h["avg_price"]),
                "qty": float(h["qty"])
            }
    
    try:
        safe_write_json(ledger_path, serialisable)
    except Exception as e:
        st.error(f"Error syncing to positions ledger: {e}")


# ── REGIME PARAMETERS (sourced from momentum_lib — single source of truth) ────
# NEW_ENTRY_THRESHOLD / DYN_N_FULL_SCORE (the regime-score band) are configurable and are
# derived from session state in the Configuration block below.
SIGNAL_WEIGHTS      = ml.DEFAULT_SIGNAL_WEIGHTS

# ── CONFIGURATION (session-state driven, rendered in Config tab) ──────────────
# Scan available xlsx files (prefer _updated.xlsx files over raw universe templates)
_all_xlsx = [f.name for f in SCRIPT_DIR.glob("*.xlsx")
             if not f.name.startswith("~") and "ranking" not in f.name.lower()]
_updated_set = set(f for f in _all_xlsx if f.endswith("_updated.xlsx"))
_cfg_files = sorted([
    f for f in _all_xlsx
    if f.endswith("_updated.xlsx") or f"{f.replace('.xlsx', '')}_updated.xlsx" not in _updated_set
])
_cfg_preferred = next((f for f in ["N750_updated.xlsx", "NSEAll_updated.xlsx", "N500_updated.xlsx"] if f in _cfg_files), None)

# Initialise session-state defaults from persistent config (first run only)
_saved_cfg = ml.load_config(str(SCRIPT_DIR))

if "cfg_file" not in st.session_state:
    saved_file = _saved_cfg.get("file", "")
    # Prefer the saved file if it exists in available files, else fall back
    if saved_file in _cfg_files:
        st.session_state.cfg_file = saved_file
    else:
        st.session_state.cfg_file = _cfg_preferred if _cfg_preferred else (_cfg_files[0] if _cfg_files else "")
if "cfg_capital" not in st.session_state:
    st.session_state.cfg_capital = _saved_cfg["capital"]
if "cfg_min_n" not in st.session_state:
    st.session_state.cfg_min_n = _saved_cfg["min_n"]
if "cfg_max_n" not in st.session_state:
    st.session_state.cfg_max_n = _saved_cfg["max_n"]
if "cfg_min_turnover" not in st.session_state:
    st.session_state.cfg_min_turnover = _saved_cfg["min_turnover"]
if "cfg_min_cmp" not in st.session_state:
    st.session_state.cfg_min_cmp = _saved_cfg["min_cmp"]
if "cfg_min_market_cap" not in st.session_state:
    st.session_state.cfg_min_market_cap = _saved_cfg["min_market_cap"]
if "cfg_eq_series_filter" not in st.session_state:
    st.session_state.cfg_eq_series_filter = _saved_cfg["eq_series_filter"]
if "cfg_circuit_filter_enabled" not in st.session_state:
    st.session_state.cfg_circuit_filter_enabled = _saved_cfg["circuit_filter_enabled"]
if "cfg_circuit_threshold" not in st.session_state:
    st.session_state.cfg_circuit_threshold = _saved_cfg["circuit_threshold"]
if "cfg_rel_dd_breach_threshold" not in st.session_state:
    st.session_state.cfg_rel_dd_breach_threshold = _saved_cfg["rel_dd_breach_threshold"]
if "cfg_hold_rank_buffer" not in st.session_state:
    st.session_state.cfg_hold_rank_buffer = _saved_cfg["hold_rank_buffer"]
if "cfg_regime_entry_threshold" not in st.session_state:
    st.session_state.cfg_regime_entry_threshold = _saved_cfg["regime_entry_threshold"]
if "cfg_regime_full_score" not in st.session_state:
    st.session_state.cfg_regime_full_score = _saved_cfg["regime_full_score"]
if "cfg_regime_filtered_universe" not in st.session_state:
    st.session_state.cfg_regime_filtered_universe = bool(_saved_cfg.get("regime_on_filtered_universe", False))

# Derive runtime values from session state
selected_file = st.session_state.cfg_file
input_path    = str(SCRIPT_DIR / selected_file)
universe      = selected_file.replace("_updated.xlsx", "").replace(".xlsx", "")
ledger_candidates = [
    SCRIPT_DIR / f"{universe}_positions_ledger.json",
    SCRIPT_DIR / "positions_ledger.json",
]
LEDGER_FILE = next((str(p) for p in ledger_candidates if p.exists()),
                   str(ledger_candidates[0]))
capital = st.session_state.cfg_capital
MIN_N   = int(st.session_state.cfg_min_n)
MAX_N   = int(st.session_state.cfg_max_n)

# Max Position Weight (%) / Max Position Size (INR) are fully derived from
# capital / MAX_N — an equal-weight share across the largest the portfolio
# can ever grow to. Not an independent setting.
max_wt     = 1.0 / MAX_N
max_wt_pct = max_wt * 100.0
max_position_size_inr = capital / MAX_N   # max INR allocatable to a single position

min_turnover_cr       = st.session_state.cfg_min_turnover
min_cmp               = st.session_state.cfg_min_cmp
min_market_cap        = st.session_state.cfg_min_market_cap
eq_series_filter      = st.session_state.cfg_eq_series_filter
circuit_filter_enabled = st.session_state.cfg_circuit_filter_enabled
circuit_threshold     = int(st.session_state.cfg_circuit_threshold)
rel_dd_breach_threshold = float(st.session_state.cfg_rel_dd_breach_threshold)
hold_rank_buffer      = int(st.session_state.cfg_hold_rank_buffer)
# Regime-score band: lower limit = entry gate, upper limit = score at which target N reaches MAX_N.
# An inconsistent pair (e.g. entry gate above the full-size score) falls back to the defaults.
_regime_band_in = (float(st.session_state.cfg_regime_entry_threshold),
                   float(st.session_state.cfg_regime_full_score))
NEW_ENTRY_THRESHOLD, DYN_N_FULL_SCORE = ml.regime_band({
    "regime_entry_threshold": _regime_band_in[0], "regime_full_score": _regime_band_in[1]})
_regime_band_ok = (NEW_ENTRY_THRESHOLD, DYN_N_FULL_SCORE) == _regime_band_in
regime_filtered_universe = bool(st.session_state.cfg_regime_filtered_universe)

# ── CONFIG ────────────────────────────────────────────────────────────────────
RFR_ANNUAL   = 0.07
TRADING_DAYS = 252
WINDOWS      = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}
rfr_daily    = RFR_ANNUAL / TRADING_DAYS
TODAY        = datetime.date.today()

params = {
        "RFR":              "7.0%",
        "Windows":          "12M / 9M / 6M / 3M",
        "Top N":            f"Dynamic ({MIN_N}–{MAX_N})",
        "Entry Gate":       f"Regime score >= {NEW_ENTRY_THRESHOLD:g}",
        "Full-Size Score":  f"Target N reaches Max Positions at regime score {DYN_N_FULL_SCORE:g}",
        "Regime Universe": ("Liquidity-filtered (MDTV + min CMP + min market cap)"
                            if regime_filtered_universe else "Whole universe"),
        "Hold Lock":        "28 days",
        "52H Filter":       ">= -25%",
        "Rel 52H DD Exit":  f"< {rel_dd_breach_threshold:.0f}% (respects hold lock)",
        "MDTV Filter":      f">= {min_turnover_cr} Cr (12M median)",
        "Min CMP Filter":   f">= Rs {min_cmp:.0f} (new entries only, holdings unaffected)" if min_cmp else "Disabled",
        "Min Market Cap Filter": f">= Rs {min_market_cap:.0f} Cr (new entries only, holdings unaffected)" if min_market_cap else "Disabled",
        "Series EQ Filter": "Enabled" if eq_series_filter else "Disabled",
        "Circuit Filter":   f"Enabled (>= {circuit_threshold} days)" if circuit_filter_enabled else "Disabled",
        "Rank Buffer":      str(hold_rank_buffer),   # manual, stored in dashboard_config.json — shared with Sharpe.py's HOLD_RANK_BUFFER
        "Cash Yield":       "6% p.a.",
        "Ledger File":      Path(LEDGER_FILE).name,
    }

# ── CACHED LOAD & COMPUTE ─────────────────────────────────────────────────────
@st.cache_data(show_spinner="Loading price data...")
def load_data(filepath):
    return ml.load_prices(filepath)

@st.cache_data(show_spinner="Loading volume data...")
def load_volume_data(filepath):
    return ml.load_volume(filepath)

@st.cache_data(show_spinner="Computing Sharpe rankings...")
def compute_all(_prices_df, _nifty_series, _stock_tickers, _volume_df,
                _min_turnover_cr, _min_cmp, _min_market_cap, _eq_series_filter, _circuit_filter_enabled,
                _circuit_threshold, _stockdb_csv, signal_weights, min_n, max_n,
                new_entry_threshold, dyn_n_full_score, regime_filtered_universe=False):
    return ml.compute_universe_rankings(
        _prices_df, _nifty_series, _stock_tickers,
        volume_df=_volume_df,
        min_turnover_cr=_min_turnover_cr,
        min_cmp=_min_cmp,
        min_market_cap=_min_market_cap,
        eq_series_filter=_eq_series_filter,
        circuit_filter_enabled=_circuit_filter_enabled,
        circuit_threshold=_circuit_threshold,
        stockdb_csv_path=_stockdb_csv,
        windows=WINDOWS,
        trading_days=TRADING_DAYS,
        rfr_annual=RFR_ANNUAL,
        signal_weights=signal_weights,
        min_n=min_n,
        max_n=max_n,
        new_entry_threshold=new_entry_threshold,
        dyn_n_full_score=dyn_n_full_score,
        regime_filtered_universe=regime_filtered_universe,
    )

def load_ledger(path):
    p = Path(path)
    if not p.exists(): return {}
    with open(p) as f: raw = json.load(f)
    ledger = {}
    for t, rec in raw.items():
        try:
            ledger[t] = {"entry_date":  datetime.date.fromisoformat(rec["entry_date"]),
                         "entry_price": float(rec["entry_price"])}
        except (KeyError, ValueError): pass
    return ledger


# ── TITLE ─────────────────────────────────────────────────────────────────────
def _render_topbar(price_date=None):
    _pill = f"<span class='dm-pill'>Prices · close of {price_date}</span>" if price_date else ""
    return (
        f"<div class='dm-topbar'><span class='dm-topbar-title'>Sharpe Momentum Strategy</span>{_pill}</div>"
        "<div class='dm-subtitle'>Rank &rarr; Filter &rarr; Size &rarr; Allocate"
        " &nbsp;|&nbsp; Dynamic Regime Engine</div>")

_topbar_slot = st.empty()
_topbar_slot.markdown(_render_topbar(), unsafe_allow_html=True)

# ── LOAD DATA ─────────────────────────────────────────────────────────────────
if not Path(input_path).exists():
    st.error(f"Data file not found: `{input_path}`"); st.stop()

try:
    prices_df, nifty_series, stock_tickers, dates = load_data(input_path)
except Exception as e:
    st.error(f"Error loading data: {e}"); st.stop()

_topbar_slot.markdown(_render_topbar(f"{dates[-1].day} {dates[-1]:%b}"), unsafe_allow_html=True)

# Load volume data (optional — returns None if VOLUME sheet absent)
try:
    volume_df = load_volume_data(input_path)
except Exception:
    volume_df = None

band_csv = SCRIPT_DIR / "STOCKDB.csv"  # Series/Band/Market-Cap source (retired Price_Band_List.csv)

try:
    result, regime_score, regime_detail = compute_all(
        prices_df, nifty_series, stock_tickers, volume_df, min_turnover_cr, min_cmp, min_market_cap,
        eq_series_filter, circuit_filter_enabled, circuit_threshold,
        str(band_csv),
        SIGNAL_WEIGHTS, MIN_N, MAX_N, NEW_ENTRY_THRESHOLD, DYN_N_FULL_SCORE,
        regime_filtered_universe)
except Exception as e:
    st.error(f"Error computing rankings: {e}"); st.stop()

# NOTE: result["SERIES"] is already set by ml.compute_universe_rankings() above
# (from STOCKDB.csv) -- no need to redundantly recompute it here.

# Why each ticker can't be bought under the CURRENT Configuration ("" = purchasable).
# Re-evaluated on every run, so Top Rankings, Full Rankings and New Entry Candidates
# always agree with the Configuration values in effect (incl. after Refresh Rankings).
purchase_block = ml.compute_purchase_blocks(
    result, prices_df,
    min_turnover_cr=min_turnover_cr, min_cmp=min_cmp, min_market_cap=min_market_cap,
    eq_series_filter=eq_series_filter, circuit_filter_enabled=circuit_filter_enabled,
    circuit_threshold=circuit_threshold, stockdb_csv_path=str(band_csv))


# Record today's regime score and load full history for trend chart
regime_history = append_regime_history(universe, regime_score, regime_detail)

dynamic_n = regime_detail["dynamic_n"]
allow_new = regime_detail["allow_new"]

# Load trade log and synchronize the positions ledger
# Tickers with no usable price are left OUT (not stored as 0.0), so every consumer falls
# back to cost basis / entry price instead of valuing the position at zero.
latest_prices = {t: px for t in stock_tickers if (px := get_latest_price(t, prices_df)) > 0}
if "live_prices" in st.session_state:
    for tk, price in st.session_state.live_prices.items():
        if price and price > 0 and tk in prices_df.index:
            latest_prices[tk] = price

tradelog = load_tradelog(universe)
tradelog_result = calculate_holdings_and_pnl(tradelog, latest_prices)
active_holdings = tradelog_result["active_holdings"]
holdings_metrics = tradelog_result["holdings_metrics"]
realized_pnl = tradelog_result["realized_pnl"]
unrealized_pnl = tradelog_result["unrealized_pnl"]

# Sync tradelog to positions ledger on startup to ensure consistency
sync_to_positions_ledger(LEDGER_FILE, active_holdings)
ledger = load_ledger(LEDGER_FILE)

cash_ledger = load_cash_ledger(universe)
cash_summary = compute_cash_ledger_summary(cash_ledger, realized_pnl)

# ── EXIT SIGNAL EVALUATION (drives the Actions Monitor tab + its status dot) ──
if not ledger:
    exit_df, exit_triggers, n_exits = pd.DataFrame(), pd.DataFrame(), 0
else:
    exit_rows = []
    for ticker, rec in ledger.items():
        held     = (TODAY - rec["entry_date"]).days
        rank_val = result.loc[ticker, "RANK"]       if ticker in result.index else np.nan
        pct52    = result.loc[ticker, "PCT_FROM_52H"] if ticker in result.index else np.nan
        reldd    = result.loc[ticker, "REL_52H_DD"] if ticker in result.index else np.nan

        # Determine explicit exit trigger category
        is_52h_breach = pd.notna(pct52) and pct52 < -25
        is_reldd_breach = pd.notna(reldd) and reldd < rel_dd_breach_threshold

        is_circuit_breach = False
        if circuit_filter_enabled and ticker in result.index and "TOTAL_CIRCUIT_HITS" in result.columns:
            c_hits = result.loc[ticker, "TOTAL_CIRCUIT_HITS"]
            if pd.notna(c_hits) and c_hits >= circuit_threshold:
                is_circuit_breach = True

        is_series_breach = False
        if eq_series_filter and ticker in result.index and "SERIES" in result.columns:
            series_val = result.loc[ticker, "SERIES"]
            if pd.notna(series_val) and str(series_val).strip() != "EQ":
                is_series_breach = True

        is_adtv_breach = False
        if ticker in result.index and "ADTV_ELIGIBLE" in result.columns:
            if not bool(result.loc[ticker, "ADTV_ELIGIBLE"]):
                is_adtv_breach = True

        if is_52h_breach:
            trigger = "52H_BREACH";      action = "⚠️ SELL IMMEDIATELY (52H drop)"
        elif is_circuit_breach:
            trigger = "CIRCUIT_BREACH";  action = "⚠️ SELL IMMEDIATELY (Circuit limit)"
        elif is_series_breach:
            trigger = "SERIES_BREACH";   action = "⚠️ SELL IMMEDIATELY (Non-EQ series)"
        elif is_adtv_breach:
            trigger = "ADTV_BREACH";     action = "⚠️ SELL IMMEDIATELY (Low MDTV)"
        elif pd.isna(rank_val):
            trigger = "FILTER_BREACH";   action = "⚠️ SELL IMMEDIATELY"
        elif is_reldd_breach and held >= 28:
            trigger = "REL_DD_BREACH";   action = "🔻 SELL (relative 52H drawdown)"
        elif is_reldd_breach and held < 28:
            trigger = "REL_DD_LOCK";     action = f"🔒 Locked (Rel DD, {held}/28d)"
        elif pd.notna(rank_val) and rank_val > int(params["Rank Buffer"]) and held >= 28:
            trigger = "RANK_EXIT";       action = "🔻 SELL (rank dropped)"
        elif pd.notna(rank_val) and rank_val > int(params["Rank Buffer"]) and held < 28:
            trigger = "HOLD_LOCK";       action = f"🔒 Locked ({held}/28d)"
        else:
            trigger = "HEALTHY";         action = "✅ HOLD"

        # Current price & unrealised P&L from tradelog
        curr_price = latest_prices.get(ticker, rec["entry_price"])
        shares = 0
        for hm in holdings_metrics:
            if hm["Ticker"] == ticker:
                shares = hm["Qty"]
                curr_price = hm["Current Price"]
                break
        unrealised_pnl_val = (curr_price - rec["entry_price"]) * shares

        exit_rows.append({
            "Ticker":          ticker,
            "Action":          action,
            "Trigger":         trigger,
            "Rank":            int(rank_val) if pd.notna(rank_val) else None,
            "52H%":            round(pct52, 1) if pd.notna(pct52) else None,
            "Rel_52H_DD":      round(reldd, 1) if pd.notna(reldd) else None,
            "Days Held":       held,
            "Entry Date":      rec["entry_date"].isoformat(),
            "Unrealised P&L":  round(unrealised_pnl_val, 0),
        })

    exit_df = pd.DataFrame(exit_rows)
    exit_triggers = exit_df[exit_df["Trigger"].str.contains("BREACH|RANK_EXIT")]
    n_exits = len(exit_triggers)

# ── REGIME HEADER ─────────────────────────────────────────────────────────────
if regime_score >= max(0.65, NEW_ENTRY_THRESHOLD):
    badge_cls, emoji = "score-high", "🟢"
elif regime_score >= NEW_ENTRY_THRESHOLD:
    badge_cls, emoji = "score-mid",  "🟡"
else:
    badge_cls, emoji = "score-low",  "🔴"

def _metric_card(label, value, delta=None):
    """Compact grey metric card (replaces st.metric to keep boxes short and on one line)."""
    _delta_html = ""
    if delta:
        _neg = str(delta).strip().startswith("-")
        _dc = "var(--neg)" if _neg else "var(--pos)"
        _arrow = "▼" if _neg else "▲"
        _delta_html = f" <span style='font-size:13px; font-weight:600; color:{_dc};'>{_arrow} {delta}</span>"
    return (
        f"<div class='dm-metric'>"
        f"<p class='dm-label'>{label}</p>"
        f"<p class='dm-value'>{value}{_delta_html}</p>"
        f"</div>")


entry_label = "NEW BUYS ALLOWED" if allow_new else f"NO NEW BUYS (< {NEW_ENTRY_THRESHOLD})"

universe_value, universe_tip = ml.regime_universe_display(regime_detail, min_turnover_cr, min_cmp, min_market_cap)
st.markdown(
    f"<div class='dm-strip'>"
    f"<div class='dm-strip-item'><p class='dm-label'>Regime</p>"
    f"<span><span class='{badge_cls}'>Score: {regime_score:.2f}</span></span></div>"
    f"<div class='dm-strip-item'><p class='dm-label'>Dynamic N</p>"
    f"<p class='dm-value'>{dynamic_n} stocks</p></div>"
    f"<div class='dm-strip-item'><p class='dm-label'>Entry Gate</p>"
    f"<p class='dm-value'>{entry_label}</p></div>"
    f"<div class='dm-strip-item' title='{html.escape(universe_tip, quote=True)}'><p class='dm-label'>Regime Universe</p>"
    f"<p class='dm-value'>{universe_value}</p></div>"
    f"<div class='dm-strip-item'><p class='dm-label'>Data Range</p>"
    f"<p class='dm-value'>{dates[0].strftime('%d-%b-%y')} to {dates[-1].strftime('%d-%b-%y')}</p></div>"
    f"</div>",
    unsafe_allow_html=True)

# Signal breakdown + trend
with st.expander("Regime Score Breakdown", expanded=False):
    live_vix, vix_source = get_live_vix()
    vix_str = f"{live_vix:.2f}" if live_vix else "N/A"
    vix_help = f"Source: {vix_source}" if vix_source else "Live VIX unavailable (both Dhan and Yahoo Finance failed)"

    adv, dec, ad_ratio = compute_ad_ratio(prices_df)
    ad_str = f"{ad_ratio:.2f}" if ad_ratio is not None else "N/A"

    sc1, sc2, sc3, sc4, sc5, sc6 = st.columns(6)
    with sc1: st.metric("EMA50 Breadth (35%)",      f"{regime_detail['ema50_score']:.3f}", help="% of stocks > own EMA50")
    with sc2: st.metric("EMA Trend Breadth (25%)",   f"{regime_detail['ema_trend_score']:.3f}", help="% of stocks with EMA50 > EMA200")
    with sc3: st.metric("52H Breadth (25%)",       f"{regime_detail['breadth_score']:.3f}")
    with sc4: st.metric("Momentum Breadth (15%)",  f"{regime_detail['momentum_score']:.3f}")
    with sc5: st.metric("Live India VIX",          vix_str, help=vix_help)
    with sc6: st.metric("1D A/D Ratio",            ad_str, help=f"{adv} Advancers / {dec} Decliners")
    if vix_source:
        st.caption(f"💹 India VIX sourced from **{vix_source}**.")
    st.progress(regime_score, text=f"Composite Regime Score: {regime_score:.3f}")

    st.markdown("---")
    st.markdown("**Regime Score Trend**")
    if len(regime_history) >= 2:
        hist_df = pd.DataFrame(regime_history)
        hist_df["date"] = pd.to_datetime(hist_df["date"]).dt.normalize()
        hist_df = hist_df.set_index("date").sort_index()
        chart_df = hist_df[["Composite", "Breadth", "Momentum"]].copy()
        chart_df["Entry Threshold"] = NEW_ENTRY_THRESHOLD
        # Keep a real datetime x field (no strftime-to-string) so Altair encodes the
        # axis as temporal and sorts chronologically — a string field gets encoded
        # as nominal and sorted alphabetically instead (e.g. "Nov" < "Oct" < "Sep").
        # Explicit "%b %d" format: st.line_chart's auto format shows weekday + date.
        plot_df = chart_df.reset_index().melt("date", var_name="Series", value_name="Score")
        trend_chart = (
            alt.Chart(plot_df).mark_line()
            .encode(
                x=alt.X("date:T", title=None, axis=alt.Axis(format="%b %d", labelAngle=0)),
                y=alt.Y("Score:Q", title=None),
                color=alt.Color("Series:N", title=None, legend=alt.Legend(orient="right"),
                                scale=alt.Scale(domain=["Composite", "Breadth", "Momentum", "Entry Threshold"],
                                                range=["#4F46E5", "#067647", "#B54708", "#000000"])),
                # Entry Threshold is the dashed reference line, like the webapp chart
                strokeDash=alt.condition(alt.datum.Series == "Entry Threshold",
                                         alt.value([6, 4]), alt.value([1, 0])),
                tooltip=[alt.Tooltip("date:T", title="Date", format="%b %d, %Y"),
                         alt.Tooltip("Series:N"),
                         alt.Tooltip("Score:Q", format=".3f")])
            .properties(height=260)
            .configure_view(strokeWidth=0)
            .configure_axis(gridColor="#E3E6EB", domainColor="#D0D5DD", labelColor="#5E6878"))
        st.altair_chart(trend_chart, use_container_width=True)
        st.caption(
            f"📊 {len(regime_history)} day(s) recorded  |  "
            f"Latest: {hist_df.index[-1].strftime('%d-%b-%Y')}  |  "
            f"Entry Threshold line = {NEW_ENTRY_THRESHOLD}")
    else:
        st.caption("📅 Trend chart appears after 2+ days of recorded data. Come back tomorrow!")

# Cap Tier breakdown
with st.expander("Market Cap Momentum Breakdown", expanded=False):


    def _tier_color(pct):
        if pct >= 60:  return "#067647", "#E8F5EE", "#067647"
        elif pct >= 30: return "#B54708", "#FEF6EA", "#B54708"
        else:           return "#B42318", "#FDEDEB", "#B42318"

    def _delta_color(d):
        if d > 0:  return "#067647"   # green  — more positive over 21d than 63d
        if d < 0:  return "#B42318"   # red    — fewer positive over 21d than 63d
        return "#98A1AE"              # grey   — identical

    def _render_dual_bars(dual_df):
        """Render side-by-side bars: 63-day vs 21-day raw return per cap tier."""
        hdr1, hdr2 = st.columns(2)
        hdr1.markdown(
            "<div style='font-weight:700; font-size:13px; color:#0E1726; "
            "padding:4px 0 4px 14px;'>📈 63-Day Raw Return &gt; 0%</div>",
            unsafe_allow_html=True)
        hdr2.markdown(
            "<div style='font-weight:700; font-size:13px; color:#4F46E5; "
            "padding:4px 0 4px 14px;'>⚡ 21-Day Raw Return &gt; 0%</div>",
            unsafe_allow_html=True)

        for _, row in dual_df.iterrows():
            tier       = row["Cap Tier"]
            total      = int(row["Total"])
            ret_pos    = int(row["63D Ret +ve"])
            ret_pct    = float(row["63D Ret % +ve"])
            ret21_pos  = int(row["21D Ret +ve"])
            ret21_pct  = float(row["21D Ret % +ve"])
            delta      = int(row["Delta (21D-63D)"])

            rf, rt, rtxt = _tier_color(ret_pct)
            sf, st_, stxt = _tier_color(ret21_pct)
            dcol = _delta_color(delta)
            delta_pp  = delta / total * 100 if total else 0.0
            delta_str = (f"+{delta} | +{delta_pp:.1f} pp" if delta > 0
                         else f"{delta} | {delta_pp:.1f} pp")

            col1, col2 = st.columns(2)
            with col1:
                st.markdown(f"""
                <div style='background:#F4F5F8; border:1px solid #E3E6EB; border-radius:8px;
                            padding:8px 14px; display:flex; align-items:center; gap:12px; margin-bottom:4px;'>
                    <div style='min-width:100px;'>
                        <div style='font-weight:600; font-size:13px; color:#0E1726;'>{tier}</div>
                        <div style='font-size:11px; color:#98A1AE; margin-top:1px;'>{ret_pos} of {total}</div>
                    </div>
                    <div style='flex:1; background:{rt}; border-radius:999px; height:8px; overflow:hidden;'>
                        <div style='width:{min(100,ret_pct):.1f}%; height:100%; background:{rf};
                                    border-radius:999px;'></div>
                    </div>
                    <div style='min-width:44px; text-align:left; font-weight:700;
                                font-size:14px; color:{rtxt};'>{ret_pct:.1f}%</div>
                </div>""", unsafe_allow_html=True)
            with col2:
                st.markdown(f"""
                <div style='background:#F4F5F8; border:1px solid #E3E6EB; border-radius:8px;
                            padding:8px 14px; display:flex; align-items:center; gap:12px; margin-bottom:4px;'>
                    <div style='min-width:100px;'>
                        <div style='font-weight:600; font-size:13px; color:#0E1726;'>{tier}</div>
                        <div style='font-size:11px; color:#98A1AE; margin-top:1px;'>
                            {ret21_pos} of {total} &nbsp;
                            <span style='color:{dcol}; font-weight:600;'>({delta_str})</span>
                        </div>
                    </div>
                    <div style='flex:1; background:{st_}; border-radius:999px; height:8px; overflow:hidden;'>
                        <div style='width:{min(100,ret21_pct):.1f}%; height:100%; background:{sf};
                                    border-radius:999px;'></div>
                    </div>
                    <div style='min-width:44px; text-align:left; font-weight:700;
                                font-size:14px; color:{stxt};'>{ret21_pct:.1f}%</div>
                </div>""", unsafe_allow_html=True)

        st.caption(
            "Delta (next to 21-Day Return) = 21-day positive count minus 63-day positive count, shown as a "
            "count and as percentage points of the tier's stock count (count / tier total), so tiers of "
            "different size compare fairly. It equals the right bar's % minus the left bar's %. "
            "Green = more stocks positive over the last 21 days than over 63 (short-term momentum improving). "
            "Red = fewer (short-term momentum fading).")

    # ── Primary view: STOCKDB-based dual metric (instant, no network) ──────────
    stockdb = load_stockdb()
    if stockdb:
        st.markdown(
            "Comparing **63-day raw return > 0%** vs **21-day raw return > 0%** across cap tiers. "
            "Classification sourced from STOCKDB.csv.")
        dual_df = compute_cap_tier_dual(result, prices_df, stock_tickers, stockdb)
        if not dual_df.empty:
            _render_dual_bars(dual_df)

        else:
            st.warning("No stocks matched STOCKDB classification. Check that tickers align.")
    else:
        st.warning("STOCKDB.csv not found. Cap tier classification unavailable.")

    # ── Optional: Yahoo Finance market cap fetch (slow) ────────────────────────
    st.markdown("---")
    with st.expander("Yahoo Finance Market Cap View (slow, ~15s)", expanded=False):
        st.markdown("Fetches live market cap from Yahoo Finance for classification. Cached for 24h.")
        if "cap_tier_summary" in st.session_state:
            def _render_tier_bars(tier_summary):
                cards_html = "<div style='display:flex; flex-direction:column; gap:5px; margin-top:6px;'>"
                for tier, row in tier_summary.iterrows():
                    pct      = float(row["% Positive"])
                    total    = int(row["Total Stocks"])
                    positive = int(row["Positive Mom Stocks"])
                    fill, track, txt = _tier_color(pct)
                    bar_w    = min(100, max(0, pct))
                    cards_html += f"""
                    <div style='background:#F4F5F8; border:1px solid #E3E6EB; border-radius:8px;
                                padding:8px 14px; display:flex; align-items:center; gap:12px;'>
                        <div style='min-width:160px;'>
                            <div style='font-weight:600; font-size:13px; color:#0E1726;'>{tier}</div>
                            <div style='font-size:11px; color:#98A1AE; margin-top:1px;'>
                                {positive} of {total} stocks
                            </div>
                        </div>
                        <div style='flex:1; background:{track}; border-radius:999px; height:8px; overflow:hidden;'>
                            <div style='width:{bar_w:.1f}%; height:100%; background:{fill};
                                        border-radius:999px; transition:width 0.4s ease;'></div>
                        </div>
                        <div style='min-width:48px; text-align:right; font-weight:700;
                                    font-size:14px; color:{txt};'>{pct:.1f}%</div>
                    </div>"""
                cards_html += "</div>"
                st.markdown(cards_html, unsafe_allow_html=True)
            _render_tier_bars(st.session_state["cap_tier_summary"])
            if st.button("Refresh Yahoo Market Cap Data", key="refresh_cap_tier"):
                del st.session_state["cap_tier_summary"]
                st.rerun()
        else:
            st.info("Yahoo Finance market cap data not yet loaded.")
            if st.button("Load Yahoo Market Cap Data", key="load_cap_tier"):
                try:
                    with st.spinner("Fetching Market Caps from Yahoo Finance (~15 seconds)..."):
                        st.session_state["cap_tier_summary"] = compute_cap_tier_momentum(
                            prices_df, stock_tickers)
                    st.rerun()
                except Exception as e:
                    st.error(f"Could not load Market Cap data: {e}")


st.divider()

# ── TABS ──────────────────────────────────────────────────────────────────────
SHOW_CASH_LEDGER_TAB = True  # toggle to re-enable the Cash Ledger tab

_actions_dot = "🔴" if n_exits > 0 else "🟢"
_tab_labels = ["Dashboard", f"{_actions_dot} Actions Monitor", "Tradelog"]
if SHOW_CASH_LEDGER_TAB:
    _tab_labels.append("Cash Ledger")
_tab_labels += ["Full Rankings", "Configuration", "Performance Tracker", "Co-relation Matrix", "Description"]

_tabs = iter(st.tabs(_tab_labels))
tab_top, tab_exits, tab_tradelog = next(_tabs), next(_tabs), next(_tabs)
if SHOW_CASH_LEDGER_TAB:
    tab_cash = next(_tabs)
tab_calcs, tab_config, tab_perf, tab_corr, tab_desc = (next(_tabs), next(_tabs), next(_tabs), next(_tabs),
                                                       next(_tabs))

# ── TAB 1: DASHBOARD ─────────────────────────────────────────────────────
with tab_top:
    st.markdown("## Dashboard")

    # Real-time MTM + Active Holdings (moved here from the Tradelog tab). Selecting a holdings
    # row prefills the Log New Transaction form on the Tradelog tab (shared session state).
    # 1. Metric Cards
    total_invested_val = sum(h["Cost Value"] for h in holdings_metrics)
    total_market_val = sum(h["Market Value"] for h in holdings_metrics)
    total_unrealized_pnl = total_market_val - total_invested_val
    total_unrealized_pnl_pct = (total_unrealized_pnl / total_invested_val * 100) if total_invested_val > 0 else 0.0

    tc1, tc2, tc3, tc4 = st.columns(4)
    with tc1:
        st.markdown(_metric_card("Total Invested (Rs)", f"Rs {total_invested_val:,.2f}"), unsafe_allow_html=True)
    with tc2:
        st.markdown(_metric_card("Current Market Value (Rs)", f"Rs {total_market_val:,.2f}"), unsafe_allow_html=True)
    with tc3:
        st.markdown(_metric_card("Unrealized PnL (MTM)", f"Rs {total_unrealized_pnl:,.2f}",
                                 delta=f"{total_unrealized_pnl_pct:+.2f}%"), unsafe_allow_html=True)
    with tc4:
        st.markdown(_metric_card("Realized PnL (Rs)", f"Rs {realized_pnl:,.2f}"), unsafe_allow_html=True)
    if tradelog_result.get("missing_price_tickers"):
        st.warning("⚠️ No price available for "
                   + ", ".join(tradelog_result["missing_price_tickers"])
                   + " — valued at cost (0 PnL) in the totals above. Check the price file, "
                   "or use Refresh Live Market Prices.")

    st.divider()

    # 2. Active Holdings: heading row with the Refresh button (not collapsible); the donuts and
    #    table below it sit in a collapsible expander, open by default.
    hc1, hc2 = st.columns([0.7, 0.3])
    with hc1:
        st.markdown("### Active Holdings")
    with hc2:
        if st.button("Refresh Live Market Prices", use_container_width=True):
            live_prices = {}
            price_source = None
            held_tickers_list = [h["Ticker"] for h in holdings_metrics]

            if holdings_metrics:
                # ── Primary: Dhan batched LTP (single /marketfeed/ltp call) ────
                if DHAN_AVAILABLE:
                    try:
                        with st.spinner("Fetching latest prices from Dhan..."):
                            live_prices, unmatched = dh.resolve_and_get_ltp(held_tickers_list)
                        if live_prices:
                            price_source = "Dhan"
                        if unmatched:
                            st.warning(
                                f"Dhan couldn't resolve {len(unmatched)} ticker(s) to a "
                                f"securityId (renamed/delisted?): {', '.join(unmatched)}")
                    except Exception as e:
                        st.warning(f"Dhan live price fetch failed ({e}) — falling back to Yahoo Finance.")
                        live_prices = {}

                # ── Fallback: yfinance per-ticker thread pool (original path) ──
                if not live_prices:
                    with st.spinner("Fetching latest prices from Yahoo Finance..."):
                        def fetch_price(tkr):
                            try:
                                return tkr, yf.Ticker(f"{tkr}.NS").fast_info.last_price
                            except:
                                try:
                                    return tkr, yf.Ticker(f"{tkr}.BO").fast_info.last_price
                                except:
                                    return tkr, None

                        with ThreadPoolExecutor(max_workers=20) as exe:
                            results = exe.map(fetch_price, held_tickers_list)
                            for tkr, price in results:
                                if price: live_prices[tkr] = price
                    if live_prices:
                        price_source = "Yahoo Finance"

            if live_prices:
                st.session_state.live_prices = live_prices
                st.session_state.live_prices_source = price_source
                st.rerun()

    with st.expander("Allocation & holdings table", expanded=True):
        if holdings_metrics:   # holdings allocation donuts (market value share), above the table
            _cap_map = {_t: ml.CAP_TIER_LABELS.get(_tr, _tr) for _t, _tr in load_stockdb().items()}
            _sec_map = ml.load_sector_map(SCRIPT_DIR / "SECTOR.csv")
            _donuts = [
                ("Holdings by Market Cap", ml.allocation_breakdown(
                    holdings_metrics, _cap_map, order=list(ml.CAP_TIER_LABELS.values()))),
                ("Holdings by Sector", ml.allocation_breakdown(holdings_metrics, _sec_map)),
            ]
            _dcols = st.columns(2)
            for _dcol, (_dtitle, _slices) in zip(_dcols, _donuts):
                with _dcol:
                    st.markdown(f"**{_dtitle}**")
                    if not _slices:
                        st.caption("No market value to chart.")
                        continue
                    _ddf = pd.DataFrame(_slices)
                    _ddf["sort_idx"] = range(len(_ddf))
                    _dlabels = list(_ddf["label"])
                    st.altair_chart(
                        alt.Chart(_ddf).mark_arc(innerRadius=55, outerRadius=95).encode(
                            theta=alt.Theta("value:Q", stack=True),
                            color=alt.Color("label:N", sort=_dlabels,
                                            scale=alt.Scale(domain=_dlabels, range=ml.donut_colors(_dlabels)),
                                            legend=alt.Legend(title=None, orient="right")),
                            order=alt.Order("sort_idx:Q"),
                            tooltip=[alt.Tooltip("label:N", title="Group"),
                                     alt.Tooltip("pct:Q", title="Weight %", format=".1f"),
                                     alt.Tooltip("value:Q", title="Market value (Rs)", format=",.0f"),
                                     alt.Tooltip("n:Q", title="Stocks")],
                        ).properties(height=220),
                        use_container_width=True)
                    _unc = next((_s for _s in _slices if _s["label"] == ml.UNCLASSIFIED), None)
                    if _unc and _dtitle.endswith("Sector"):
                        st.caption(f"{_unc['pct']:.0f}% of holdings value ({_unc['n']} stock"
                                   f"{'' if _unc['n'] == 1 else 's'}) is not in SECTOR.csv (shown as Unclassified).")

        # Initialize state keys for tracking row selection and dropdown state
        if "last_selected_row" not in st.session_state:
            st.session_state.last_selected_row = None
        if "last_seen_ticker" not in st.session_state:
            st.session_state.last_seen_ticker = None

        if not holdings_metrics:
            st.info("No active holdings found. Log a BUY trade on the Tradelog tab to open a position.")
        else:
            holdings_df = pd.DataFrame(holdings_metrics)
            cols_order = ["Ticker", "Qty", "Avg Price", "Current Price", "Cost Value", "Market Value", "Unrealized PnL", "Unrealized PnL %", "First Buy Date"]
            holdings_df = holdings_df[cols_order].sort_values(by="Unrealized PnL", ascending=False)

            def style_holdings(row):
                pnl = row["Unrealized PnL"]
                if pnl > 0:
                    return ["background-color:#E8F5EE;"] * len(row)
                elif pnl < 0:
                    return ["background-color:#FDEDEB;"] * len(row)
                return [""] * len(row)

            event = st.dataframe(
                holdings_df.style.apply(style_holdings, axis=1).format(
                    {"Qty": "{:,.0f}", "Avg Price": "Rs {:,.2f}", "Current Price": "Rs {:,.2f}",
                     "Cost Value": "Rs {:,.2f}", "Market Value": "Rs {:,.2f}",
                     "Unrealized PnL": "Rs {:,.2f}", "Unrealized PnL %": "{:+.2f}%",
                     "First Buy Date": lambda x: x.isoformat() if hasattr(x, "isoformat") else str(x)}, na_rep="—"
                ),
                use_container_width=True, hide_index=True,
                on_select="rerun",
                selection_mode="single-row"
            )

            # Extract selected row details
            rows = []
            if event and hasattr(event, "selection"):
                if hasattr(event.selection, "rows"):
                    rows = event.selection.rows
                elif isinstance(event.selection, dict):
                    rows = event.selection.get("rows", [])

            if rows:
                selected_row_idx = rows[0]
                if st.session_state.last_selected_row != selected_row_idx:
                    selected_row = holdings_df.iloc[selected_row_idx]
                    st.session_state.tradelog_select_ticker = selected_row["Ticker"]
                    st.session_state.tradelog_qty = int(selected_row["Qty"])
                    st.session_state.tradelog_price = float(selected_row["Current Price"])
                    st.session_state.last_selected_row = selected_row_idx
                    st.session_state.last_seen_ticker = selected_row["Ticker"]
            else:
                st.session_state.last_selected_row = None

    st.divider()

    # Calculate exact portfolio valuation based on active holdings
    actual_cost_basis = sum(h["Cost Value"] for h in holdings_metrics)
    
    # Cash = Starting Capital - What we spent
    actual_cash_liquid = capital - actual_cost_basis
    actual_cash_liquid = max(0.0, actual_cash_liquid) # Prevent negative cash display
    
    # Weights strictly based on original configuration capital
    actual_equity_wt = (actual_cost_basis / capital) if capital > 0 else 0.0
    actual_cash_wt = (actual_cash_liquid / capital) if capital > 0 else 0.0

    mc1, mc2, mc3, mc4 = st.columns(4)
    with mc1: st.markdown(_metric_card("Equity Deployed", f"Rs {actual_cost_basis:,.0f}"), unsafe_allow_html=True)
    with mc2: st.markdown(_metric_card("Equity Weight",   f"{actual_equity_wt:.1%}"), unsafe_allow_html=True)
    with mc3: st.markdown(_metric_card("Cash (Liquid)",   f"Rs {actual_cash_liquid:,.0f}"), unsafe_allow_html=True)
    with mc4: st.markdown(_metric_card("Cash Weight",     f"{actual_cash_wt:.1%}"), unsafe_allow_html=True)


# ── TAB 2: ACTIONS MONITOR ────────────────────────────────────────────────────
with tab_exits:
    st.markdown(f"## {_actions_dot} Actions Monitor")

    if not ledger:
        st.info(f"No open positions found in ledger `{Path(LEDGER_FILE).name}`. "
                "Nothing to evaluate.")
    else:
        # exit_df / exit_triggers / n_exits are computed earlier (right after the
        # ledger loads) so the Actions Monitor tab label can reflect them too.

        # ── Section 1: Exit Evaluation table ──────────────────────────────────
        if n_exits > 0:
            st.error(f"🚨 **{n_exits} EXIT SIGNAL(S) — Action Required!**")
            st.markdown("#### Exits Required")

            def style_exit_rows(row):
                if "SELL IMMEDIATELY" in str(row["Action"]): return ["background-color:#FDEDEB; font-weight:bold;"] * len(row)
                if "SELL" in str(row["Action"]):             return ["background-color:#FEF6EA;"] * len(row)
                return [""] * len(row)

            st.dataframe(
                exit_triggers.style.apply(style_exit_rows, axis=1).format(
                    {"Rank": "{:.0f}", "Unrealised P&L": "Rs {:,.0f}"}, na_rep="—"),
                use_container_width=True, hide_index=True)
        else:
            st.success(f"✅ All {len(ledger)} positions healthy. No exits triggered.")

        # ── Section 2: Summary Banner ─────────────────────────────────────────
        st.divider()
        n_current_holdings = len(ledger)
        n_after_exits = n_current_holdings - n_exits
        n_new_positions = dynamic_n - n_after_exits

        if n_new_positions > 0 and allow_new:
            bc1, bc2, bc3, bc4 = st.columns(4)
            with bc1: st.markdown(_metric_card("Max Stocks Allowed", f"{dynamic_n}"), unsafe_allow_html=True)
            with bc2: st.markdown(_metric_card("Current Holdings", f"{n_current_holdings}"), unsafe_allow_html=True)
            with bc3: st.markdown(_metric_card("Positions to Exit", f"{n_exits}"), unsafe_allow_html=True)
            with bc4: st.markdown(_metric_card("New Positions", f"{n_new_positions}", delta=f"+{n_new_positions}"), unsafe_allow_html=True)
        else:
            bc1, bc2, bc3 = st.columns(3)
            with bc1: st.markdown(_metric_card("Max Stocks Allowed", f"{dynamic_n}"), unsafe_allow_html=True)
            with bc2: st.markdown(_metric_card("Current Holdings", f"{n_current_holdings}"), unsafe_allow_html=True)
            with bc3: st.markdown(_metric_card("Positions to Exit", f"{n_exits}"), unsafe_allow_html=True)

        # ── Section 3: New Entries table ───────────────────────────────────────
        if n_new_positions > 0 and allow_new:
            st.divider()
            st.markdown("#### 🆕 New Entry Candidates")

            # Identify tickers to exclude (currently held + flagged for exit stays excluded)
            held_tickers = set(ledger.keys())
            # Pick top-ranked eligible stocks not currently held
            entry_candidates = []
            for ticker in result.index:
                if ticker in held_tickers:
                    continue
                if purchase_block.get(ticker, ""):
                    continue  # blocked from purchase by the current Configuration (new entries only; held positions unaffected)
                if len(entry_candidates) >= n_new_positions:
                    break
                entry_candidates.append(ticker)

            if not entry_candidates:
                st.info("No eligible entry candidates found in the current ranking.")
            else:
                # Calculate available cash after exits
                exit_tickers = set(exit_triggers["Ticker"].tolist()) if n_exits > 0 else set()
                cost_basis_after_exits = sum(
                    h["Cost Value"] for h in holdings_metrics
                    if h["Ticker"] not in exit_tickers
                )
                available_cash = max(0.0, capital - cost_basis_after_exits)

                # Compute inverse-vol weights for entry candidates
                raw_entry_w = {}
                for t in entry_candidates:
                    if t not in prices_df.index:
                        continue
                    px = prices_df.loc[t].dropna()
                    if len(px) > 10:
                        vols = []
                        for w in [252, 189, 126, 63]:
                            pw = px.iloc[-w:] if len(px) >= w else px
                            lr = np.diff(np.log(pw.values))
                            if len(lr) > 5: vols.append(np.std(lr, ddof=1) * np.sqrt(252))
                        comp = result.loc[t, "COMPOSITE"] if t in result.index else 1.0
                        raw_entry_w[t] = comp / np.mean(vols) if vols and np.mean(vols) > 0 else comp
                    else:
                        raw_entry_w[t] = result.loc[t, "COMPOSITE"] if t in result.index else 1.0

                total_w = sum(raw_entry_w.values())
                entry_weights = {}
                for t in raw_entry_w:
                    nw           = raw_entry_w[t] / total_w if total_w > 0 else 1.0 / len(raw_entry_w)
                    raw_alloc    = nw * capital
                    capped_alloc = min(raw_alloc, max_position_size_inr)
                    entry_weights[t] = capped_alloc / capital if capital > 0 else 0.0

                # Target investment amount based on total capital
                # (capped at Max Position Size (INR), set in Configuration)
                total_needed = sum(entry_weights[t] * capital for t in entry_weights)

                if available_cash <= 0:
                    st.info("ℹ️ No cash available for new entries.")
                else:
                    if total_needed > available_cash * 1.01:  # small tolerance
                        st.warning("⚠️ Insufficient cash for all entries — allocation pro-rata scaled to available cash.")
                        scale = available_cash / total_needed
                    else:
                        scale = 1.0

                    # Circuit-hit frequency (UC/LC over trailing 252 sessions) — always shown
                    # here regardless of the Circuit Hit Frequency Filter setting.
                    try:
                        entry_circuit_df = ml.compute_circuit_hits(
                            prices_df, entry_candidates, str(band_csv), lookback_period=252)
                    except Exception:
                        entry_circuit_df = None

                    entry_rows = []
                    for t in entry_candidates:
                        if t not in entry_weights:
                            continue
                        inv_amount = min(entry_weights[t] * capital * scale, available_cash)
                        ltp = latest_prices.get(t, 0.0)
                        qty = int(inv_amount // ltp) if ltp > 0 else 0
                        rank_val = result.loc[t, "RANK"] if t in result.index else np.nan
                        pct52 = result.loc[t, "PCT_FROM_52H"] if t in result.index else np.nan

                        if entry_circuit_df is not None and t in entry_circuit_df.index:
                            uc_hits = int(entry_circuit_df.loc[t, "UC_COUNT"])
                            lc_hits = int(entry_circuit_df.loc[t, "LC_COUNT"])
                            circuit_hits_str = f"{uc_hits} / {lc_hits}"
                        else:
                            circuit_hits_str = "—"

                        entry_rows.append({
                            "Ticker":         t,
                            "Action":         "🟢 BUY",
                            "Rank":           int(rank_val) if pd.notna(rank_val) else None,
                            "52H%":           round(pct52, 1) if pd.notna(pct52) else None,
                            "Inv. Amount":    round(inv_amount, 0),
                            "Qty to Purchase": qty,
                            "Circuit Hits (UC/LC)": circuit_hits_str,
                        })

                    if entry_rows:
                        entry_df = pd.DataFrame(entry_rows)

                        def style_entry_rows(row):
                            return ["background-color:#E8F5EE;"] * len(row)

                        st.dataframe(
                            entry_df.style.apply(style_entry_rows, axis=1).format(
                                {"Rank": "{:.0f}", "Inv. Amount": "Rs {:,.0f}",
                                 "Qty to Purchase": "{:,.0f}"}, na_rep="—"),
                            use_container_width=True, hide_index=True)

                        st.caption(
                            f"Available Cash: **Rs {available_cash:,.0f}**  |  "
                            f"Total Allocation: **Rs {sum(r['Inv. Amount'] for r in entry_rows):,.0f}**")
                    else:
                        st.info("No eligible entry candidates could be allocated.")

        elif not allow_new:
            st.divider()
            st.warning(f"⛔ Regime Score ({regime_score:.2f}) below threshold ({NEW_ENTRY_THRESHOLD}) — no new entries permitted.")

        # ── Section 4: Full holdings summary ──────────────────────────────────
        st.divider()
        st.markdown("#### All Positions")

        def style_all_positions(row):
            if "SELL IMMEDIATELY" in str(row["Action"]): return ["background-color:#FDEDEB; font-weight:bold;"] * len(row)
            if "SELL" in str(row["Action"]):             return ["background-color:#FEF6EA;"] * len(row)
            if "Locked"  in str(row["Action"]):          return ["background-color:#EFF7FC;"] * len(row)
            return ["background-color:#E8F5EE;"] * len(row)

        st.dataframe(exit_df.style.apply(style_all_positions, axis=1).format(
                         {"Rank": "{:.0f}", "Unrealised P&L": "Rs {:,.0f}"}, na_rep="—"),
                     use_container_width=True, hide_index=True)

        st.markdown(
            f"**Positions:** {len(ledger)}  |  "
            f"**52H Exits:** {len(exit_df[exit_df['Trigger']=='52H_BREACH'])}  |  "
            f"**Rel DD Exits:** {len(exit_df[exit_df['Trigger']=='REL_DD_BREACH'])}  |  "
            f"**Rank Exits:** {len(exit_df[exit_df['Trigger']=='RANK_EXIT'])}  |  "
            f"**Hold-Locked:** {len(exit_df[exit_df['Trigger'].isin(['HOLD_LOCK', 'REL_DD_LOCK'])])}  |  "
            f"**Healthy:** {len(exit_df[exit_df['Trigger']=='HEALTHY'])}")

# ── TAB 3: TRADELOG ─────────────────────────────────────────────────────
with tab_tradelog:
    st.markdown("## Tradelog")

    # 3. Log Trade Form & Transaction History
    st.markdown("### Log New Transaction")
    
    # Deferred reset: apply pending resets BEFORE widgets are instantiated
    if st.session_state.get("_pending_trade_reset"):
        st.session_state.tradelog_qty = 10
        if "tradelog_select_ticker" in st.session_state:
            st.session_state.tradelog_price = float(
                get_latest_price(st.session_state.tradelog_select_ticker, prices_df))
        st.session_state.last_selected_row = None
        del st.session_state["_pending_trade_reset"]

    # Initialize inputs session state if not set
    if "tradelog_select_ticker" not in st.session_state:
        st.session_state.tradelog_select_ticker = stock_tickers[0]
    if "tradelog_qty" not in st.session_state:
        st.session_state.tradelog_qty = 10
    if "tradelog_price" not in st.session_state:
        selected_ticker = st.session_state.tradelog_select_ticker
        st.session_state.tradelog_price = float(get_latest_price(selected_ticker, prices_df))
    
    with st.form(key="add_trade_form", clear_on_submit=True):
        col_ticker, col_act, col_dt = st.columns([2, 1, 1])
        
        with col_ticker:
            selected_ticker = st.selectbox(
                "Select Ticker", 
                options=stock_tickers, 
                index=stock_tickers.index(st.session_state.tradelog_select_ticker)
                    if st.session_state.tradelog_select_ticker in stock_tickers else 0,
                help="Select stock from the universe to trade"
            )
        with col_act:
            trade_action = st.radio("Action", ["BUY", "SELL"], horizontal=True)
        with col_dt:
            trade_date = st.date_input("Transaction Date", datetime.date.today())
        
        col_q, col_p, col_spacer = st.columns([1, 1, 2])
        with col_q:
            trade_qty = st.number_input("Quantity", min_value=1, step=1, value=st.session_state.tradelog_qty)
        with col_p:
            trade_price = st.number_input("Price per Share (INR)", min_value=0.01, step=0.01, value=float(st.session_state.tradelog_price))
            
        submit_trade = st.form_submit_button("Record Transaction", use_container_width=True)
        
        if submit_trade:
            # Update the ticker in session state from the form selection
            st.session_state.tradelog_select_ticker = selected_ticker
            
            # Strict validation: block SELL exceeding holdings
            curr_qty = active_holdings.get(selected_ticker, {}).get("qty", 0.0)
            if trade_action == "SELL" and trade_qty > curr_qty:
                st.error(
                    f"❌ Cannot SELL {trade_qty} shares of {selected_ticker} — "
                    f"you only hold {curr_qty:.0f} shares. Trade not recorded."
                )
            else:
                # Build candidate tradelog and validate full integrity
                new_trade = {
                    "id": str(uuid.uuid4()),
                    "date": trade_date.isoformat(),
                    "timestamp": datetime.datetime.now().isoformat(),
                    "ticker": selected_ticker,
                    "action": trade_action,
                    "quantity": int(trade_qty),
                    "price": float(trade_price)
                }
                
                updated_tradelog = tradelog + [new_trade]
                is_valid, err_msg = validate_tradelog_integrity(updated_tradelog)
                
                if not is_valid:
                    st.error(f"❌ Trade rejected — would cause inconsistent state: {err_msg}")
                else:
                    save_tradelog(universe, updated_tradelog)
                    
                    # Recalculate holdings & sync positions ledger
                    new_calc = calculate_holdings_and_pnl(updated_tradelog, latest_prices)
                    sync_to_positions_ledger(LEDGER_FILE, new_calc["active_holdings"])
                    
                    # Set deferred reset flag — will be applied on next rerun BEFORE widgets
                    st.session_state._pending_trade_reset = True
                    
                    st.success(f"Successfully recorded {trade_action} {trade_qty} shares of {selected_ticker} @ Rs {trade_price:.2f}!")
                    st.rerun()

    st.divider()

    # 4. Chronological Transaction Table & Deletion
    th_col1, th_col2 = st.columns([3, 1])
    with th_col1:
        st.markdown("### Transaction History & Management")
    if not tradelog:
        st.info("No transactions logged yet.")
    else:
        with th_col2:
            st.download_button(
                "Download Excel", export_tradelog_to_xlsx_bytes(tradelog),
                file_name=f"{universe}_tradelog.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        display_tx = []
        for tx in reversed(tradelog):
            display_tx.append({
                "Date": tx["date"],
                "Ticker": tx["ticker"],
                "Action": tx["action"],
                "Quantity": tx["quantity"],
                "Price": tx["price"],
                "Total Value": tx["quantity"] * tx["price"]
            })
            
        display_df = pd.DataFrame(display_tx)
        
        def style_txs(row):
            if row["Action"] == "BUY":
                return ["background-color:#E8F5EE;"] * len(row)
            elif row["Action"] == "SELL":
                return ["background-color:#FDEDEB;"] * len(row)
            return [""] * len(row)
            
        st.dataframe(
            display_df.style.apply(style_txs, axis=1).format(
                {"Quantity": "{:,.0f}", "Price": "Rs {:,.2f}", "Total Value": "Rs {:,.2f}"}
            ),
            use_container_width=True, hide_index=True
        )
        st.markdown("#### Edit Existing Transaction")
        tx_options_edit = [
            f"{tx['date']} | {tx['action']} {tx['quantity']} {tx['ticker']} @ Rs{tx['price']} (ID: {tx['id']})"
            for tx in reversed(tradelog)
        ]
        selected_choice = st.selectbox(
            "Select transaction to edit (useful for adjusting entry prices/quantities)",
            options=["-- Select Transaction to Edit --"] + tx_options_edit,
            key="edit_tx_selectbox"
        )
        
        if selected_choice != "-- Select Transaction to Edit --":
            parts = selected_choice.split("(ID: ")
            edit_id = parts[1].rstrip(")") if len(parts) > 1 else None
            target_tx = next((tx for tx in tradelog if tx["id"] == edit_id), None)
            
            if target_tx:
                st.info(f"Editing transaction ID: {target_tx['id']}")
                with st.form(key="edit_tx_form", clear_on_submit=False):
                    col_edit_ticker, col_edit_act, col_edit_dt, col_edit_qty, col_edit_pr = st.columns(5)
                    
                    with col_edit_ticker:
                        try:
                            ticker_idx = stock_tickers.index(target_tx["ticker"])
                        except ValueError:
                            ticker_idx = 0
                        edit_ticker = st.selectbox("Ticker", options=stock_tickers, index=ticker_idx)
                    with col_edit_act:
                        edit_action = st.radio("Action", ["BUY", "SELL"], index=0 if target_tx["action"].upper() == "BUY" else 1, horizontal=True)
                    with col_edit_dt:
                        try:
                            dt_val = datetime.date.fromisoformat(target_tx["date"])
                        except ValueError:
                            dt_val = datetime.date.today()
                        edit_date = st.date_input("Date", dt_val)
                    with col_edit_qty:
                        edit_qty = st.number_input("Quantity", min_value=1, step=1, value=int(target_tx["quantity"]))
                    with col_edit_pr:
                        edit_price = st.number_input("Price (INR)", min_value=0.01, step=0.01, value=float(target_tx["price"]))
                        
                    submit_edit = st.form_submit_button("Save Changes", use_container_width=True)
                    
                    if submit_edit:
                        idx_to_update = next((i for i, tx in enumerate(tradelog) if tx["id"] == edit_id), None)
                        if idx_to_update is not None:
                            # Build candidate tradelog with the edit applied
                            candidate_tradelog = [tx.copy() for tx in tradelog]
                            candidate_tradelog[idx_to_update]["ticker"] = edit_ticker
                            candidate_tradelog[idx_to_update]["action"] = edit_action
                            candidate_tradelog[idx_to_update]["date"] = edit_date.isoformat()
                            candidate_tradelog[idx_to_update]["quantity"] = int(edit_qty)
                            candidate_tradelog[idx_to_update]["price"] = float(edit_price)
                            
                            # Validate integrity of the resulting tradelog
                            is_valid, err_msg = validate_tradelog_integrity(candidate_tradelog)
                            if not is_valid:
                                st.error(
                                    f"❌ Edit rejected — would cause inconsistent holdings: {err_msg}. "
                                    f"The original transaction has NOT been modified."
                                )
                            else:
                                save_tradelog(universe, candidate_tradelog)
                                
                                new_calc = calculate_holdings_and_pnl(candidate_tradelog, latest_prices)
                                sync_to_positions_ledger(LEDGER_FILE, new_calc["active_holdings"])
                                
                                st.success("Successfully updated transaction and synced positions ledger!")
                                st.rerun()

        st.divider()
        
        st.markdown("#### Delete Transactions")
        tx_options = [
            f"{tx['date']} | {tx['action']} {tx['quantity']} {tx['ticker']} @ Rs{tx['price']} (ID: {tx['id']})"
            for tx in reversed(tradelog)
        ]
        selected_to_delete = st.multiselect(
            "Select transactions to delete (useful for fixing entries)",
            options=tx_options,
            help="Select one or more transactions to permanently delete"
        )
        
        if selected_to_delete:
            if st.button("Delete Selected", type="secondary", use_container_width=True):
                ids_to_delete = []
                for choice in selected_to_delete:
                    parts = choice.split("(ID: ")
                    if len(parts) > 1:
                        ids_to_delete.append(parts[1].rstrip(")"))
                
                candidate_tradelog = [tx for tx in tradelog if tx["id"] not in ids_to_delete]
                
                # Validate integrity of the resulting tradelog
                is_valid, err_msg = validate_tradelog_integrity(candidate_tradelog)
                if not is_valid:
                    st.error(
                        f"❌ Deletion rejected — removing these transaction(s) would cause "
                        f"inconsistent holdings: {err_msg}. No transactions were deleted."
                    )
                else:
                    save_tradelog(universe, candidate_tradelog)
                    
                    new_calc = calculate_holdings_and_pnl(candidate_tradelog, latest_prices)
                    sync_to_positions_ledger(LEDGER_FILE, new_calc["active_holdings"])
                    
                    st.success(f"Deleted {len(ids_to_delete)} transaction(s) and synchronized positions ledger!")
                    st.rerun()

# ── TAB: CASH LEDGER ──────────────────────────────────────────────────────────
if SHOW_CASH_LEDGER_TAB:
    with tab_cash:
        st.markdown("## Cash Ledger")
        st.caption("Track every deposit, withdrawal, dividend, interest credit and fee moving "
                   "into or out of the portfolio — independent of stock trades.")

        # 1. Metric Cards
        cc1, cc2, cc3, cc4 = st.columns(4)
        with cc1:
            st.markdown(_metric_card("Total Deposits", f"Rs {cash_summary['by_type']['Deposit']:,.2f}"), unsafe_allow_html=True)
        with cc2:
            st.markdown(_metric_card("Total Withdrawals", f"Rs {cash_summary['by_type']['Withdrawal']:,.2f}"), unsafe_allow_html=True)
        with cc3:
            st.markdown(_metric_card("Realized PnL (Rs)", f"Rs {realized_pnl:,.2f}"), unsafe_allow_html=True)
        with cc4:
            st.markdown(_metric_card("Net Cash Contributed", f"Rs {cash_summary['net']:,.2f}"), unsafe_allow_html=True)

        st.caption(f"Fees/Charges paid to date: Rs {cash_summary['by_type']['Fees/Charges']:,.2f}")

        st.divider()

        # 3. Log New Entry
        st.markdown("### Log New Cash Entry")

        if st.session_state.get("_pending_cash_reset"):
            st.session_state.cash_amount = 0.0
            st.session_state.cash_note = ""
            del st.session_state["_pending_cash_reset"]

        with st.form(key="add_cash_form", clear_on_submit=True):
            col_type, col_dt, col_amt = st.columns([1, 1, 1])
            with col_type:
                cash_type = st.selectbox("Type", options=CASH_ENTRY_TYPES, key="cash_type")
            with col_dt:
                cash_date = st.date_input("Date", datetime.date.today(), key="cash_date")
            with col_amt:
                cash_amount = st.number_input("Amount (INR)", min_value=0.0, step=1000.0,
                                               format="%.2f", key="cash_amount")

            cash_note = st.text_input("Note (optional)", key="cash_note",
                                       placeholder="e.g. Salary top-up, broker payout, AMC fee")

            submit_cash = st.form_submit_button("Record Cash Entry", use_container_width=True)

            if submit_cash:
                if cash_amount <= 0:
                    st.error("❌ Amount must be greater than zero. Entry not recorded.")
                else:
                    if cash_type in CASH_OUTFLOW_TYPES and cash_amount > cash_summary['net'] + 1e-9:
                        st.warning(
                            f"⚠️ This {cash_type.lower()} of Rs {cash_amount:,.2f} exceeds the "
                            f"current net cash contributed (Rs {cash_summary['net']:,.2f}). "
                            f"Recorded anyway — investment gains/proceeds outside the ledger "
                            f"may cover the difference.")
                    new_entry = {
                        "id": str(uuid.uuid4()),
                        "date": cash_date.isoformat(),
                        "timestamp": datetime.datetime.now().isoformat(),
                        "type": cash_type,
                        "amount": float(cash_amount),
                        "note": cash_note.strip(),
                    }
                    updated_ledger = cash_ledger + [new_entry]
                    save_cash_ledger(universe, updated_ledger)
                    st.session_state._pending_cash_reset = True
                    st.success(f"Successfully recorded {cash_type} of Rs {cash_amount:,.2f}!")
                    st.rerun()

        st.divider()

        # 4. Transaction History, Edit & Delete
        st.markdown("### Cash Transaction History")
        if not cash_ledger:
            st.info("No cash transactions logged yet.")
        else:
            with_balance = compute_cash_ledger_running_balance(cash_ledger)
            display_cash = [{
                "Date":    e["date"],
                "Type":    e["type"],
                "Amount":  e["amount"],
                "Balance": e["balance"],
                "Note":    e.get("note", ""),
            } for e in reversed(with_balance)]

            display_cash_df = pd.DataFrame(display_cash)

            def style_cash(row):
                if row["Type"] in CASH_INFLOW_TYPES:
                    return ["background-color:#E8F5EE;"] * len(row)
                return ["background-color:#FDEDEB;"] * len(row)

            st.dataframe(
                display_cash_df.style.apply(style_cash, axis=1).format(
                    {"Amount": "Rs {:,.2f}", "Balance": "Rs {:,.2f}"}
                ),
                use_container_width=True, hide_index=True
            )

            st.markdown("#### Edit Existing Entry")
            cash_options_edit = [
                f"{e['date']} | {e['type']} Rs{e['amount']:,.2f} (ID: {e['id']})"
                for e in reversed(cash_ledger)
            ]
            selected_cash_choice = st.selectbox(
                "Select entry to edit",
                options=["-- Select Entry to Edit --"] + cash_options_edit,
                key="edit_cash_selectbox"
            )

            if selected_cash_choice != "-- Select Entry to Edit --":
                parts = selected_cash_choice.split("(ID: ")
                edit_cash_id = parts[1].rstrip(")") if len(parts) > 1 else None
                target_cash = next((e for e in cash_ledger if e["id"] == edit_cash_id), None)

                if target_cash:
                    st.info(f"Editing entry ID: {target_cash['id']}")
                    with st.form(key="edit_cash_form", clear_on_submit=False):
                        col_ec_type, col_ec_dt, col_ec_amt = st.columns(3)
                        with col_ec_type:
                            edit_cash_type = st.selectbox(
                                "Type", options=CASH_ENTRY_TYPES,
                                index=CASH_ENTRY_TYPES.index(target_cash["type"])
                                    if target_cash["type"] in CASH_ENTRY_TYPES else 0)
                        with col_ec_dt:
                            try:
                                ec_dt_val = datetime.date.fromisoformat(target_cash["date"])
                            except ValueError:
                                ec_dt_val = datetime.date.today()
                            edit_cash_date = st.date_input("Date", ec_dt_val)
                        with col_ec_amt:
                            edit_cash_amount = st.number_input(
                                "Amount (INR)", min_value=0.01, step=1000.0, format="%.2f",
                                value=float(target_cash["amount"]))

                        edit_cash_note = st.text_input("Note", value=target_cash.get("note", ""))

                        submit_cash_edit = st.form_submit_button("Save Changes", use_container_width=True)

                        if submit_cash_edit:
                            idx_to_update = next((i for i, e in enumerate(cash_ledger) if e["id"] == edit_cash_id), None)
                            if idx_to_update is not None:
                                candidate_ledger = [e.copy() for e in cash_ledger]
                                candidate_ledger[idx_to_update]["type"] = edit_cash_type
                                candidate_ledger[idx_to_update]["date"] = edit_cash_date.isoformat()
                                candidate_ledger[idx_to_update]["amount"] = float(edit_cash_amount)
                                candidate_ledger[idx_to_update]["note"] = edit_cash_note.strip()

                                save_cash_ledger(universe, candidate_ledger)
                                st.success("Successfully updated cash entry!")
                                st.rerun()

            st.divider()

            st.markdown("#### Delete Entries")
            cash_options_delete = [
                f"{e['date']} | {e['type']} Rs{e['amount']:,.2f} (ID: {e['id']})"
                for e in reversed(cash_ledger)
            ]
            selected_cash_to_delete = st.multiselect(
                "Select entries to delete",
                options=cash_options_delete,
                help="Select one or more cash entries to permanently delete"
            )

            if selected_cash_to_delete:
                if st.button("Delete Selected Cash Entries", type="secondary", use_container_width=True):
                    cash_ids_to_delete = []
                    for choice in selected_cash_to_delete:
                        parts = choice.split("(ID: ")
                        if len(parts) > 1:
                            cash_ids_to_delete.append(parts[1].rstrip(")"))

                    candidate_ledger = [e for e in cash_ledger if e["id"] not in cash_ids_to_delete]
                    save_cash_ledger(universe, candidate_ledger)
                    st.success(f"Deleted {len(cash_ids_to_delete)} cash entry(ies)!")
                    st.rerun()

# ── TAB 4: FULL RANKINGS ──────────────────────────────────────────────────────
with tab_calcs:
    st.markdown("## Full Universe Rankings")

    # Ticker search: while it has terms it looks across the whole universe, so "Show top N" is
    # ignored (and disabled); Eligibility and Sort by still apply. Read from session state first
    # so the slider can be disabled before the box itself is drawn.
    _search_terms = ml.ticker_search_terms(st.session_state.get("full_rank_search", ""))
    _held_only = bool(st.session_state.get("full_rank_held_only", False))

    # Clenow score: Sharpe.py writes it to the CALCS sheet of <universe>_rankings.xlsx only (it is
    # not part of `result`), so it is read from there and is as of that Sharpe.py run.
    _clenow, _clenow_ts = ml.load_clenow_scores_from_workbook(SCRIPT_DIR / f"{universe}_rankings.xlsx")
    # All-time high: Sharpe.py computes ATH / ATH_DATE / PCT_FROM_ATH into the same CALCS sheet.
    _ath, _ath_ts = ml.load_ath_from_workbook(SCRIPT_DIR / f"{universe}_rankings.xlsx")
    # 2-year return: Sharpe.py computes RET_2Y / RET_2Y_NOTE into the same CALCS sheet.
    _ret2y, _ret2y_ts = ml.load_ret2y_from_workbook(SCRIPT_DIR / f"{universe}_rankings.xlsx")

    fc1, fc2, fc3, fc4 = st.columns(4)
    with fc1:
        filter_elig = st.selectbox("Eligibility",
                                    ["All", "Eligible only", "Disqualified only"])
    with fc2:
        top_n_show = st.slider("Show top N", 10, len(result),
                                min(100, len(result)), 10, disabled=bool(_search_terms) or _held_only)
    _no_band = ml.no_band_tickers(str(band_csv))   # None: no price bands, so the circuit column is hidden
    with fc3:
        sort_col = st.selectbox("Sort by",
                                 ["RANK", "COMPOSITE", "RES_MOM"]
                                 + (["CLENOW_SCORE"] if _clenow is not None else [])
                                 + ["PCT_FROM_52H"]
                                 + (["PCT_FROM_ATH"] if _ath is not None else [])
                                 + ["REL_52H_DD"]
                                 + (["2Y Ret"] if _ret2y is not None else [])
                                 + (["MDTV 12M (Cr)"] if "TURNOVER_12M" in result.columns else [])
                                 + (["Circuit Hits (UC/LC)"] if _no_band is not None else []))
    with fc4:
        st.text_input("Search ticker", key="full_rank_search", placeholder="e.g. SBC, HFCL",
                      help="Case-insensitive, partial match; separate several with commas or spaces. "
                           "Press Enter to apply. Searches the whole universe (Show top N is ignored).")
        st.checkbox("Current holdings only", key="full_rank_held_only",
                    help="Show only the stocks you hold now (from the trade log). Combines with Eligibility, "
                         "Sort by and Search; Show top N is ignored.")

    display_cols = ["RANK", "SERIES", "COMPOSITE", "SHARPE_3"]
    for c in ["RES_MOM", "PCT_FROM_52H", "REL_52H_DD", "BETA"]:
        if c in result.columns: display_cols.append(c)

    calcs_df = result[[c for c in display_cols if c in result.columns]].copy()
    if _clenow is not None:   # right after RES_MOM
        _pos = (list(calcs_df.columns).index("RES_MOM") + 1) if "RES_MOM" in calcs_df.columns else len(calcs_df.columns)
        calcs_df.insert(_pos, "CLENOW_SCORE", _clenow.reindex(calcs_df.index))
    if _ath is not None:      # right after PCT_FROM_52H
        _pos = (list(calcs_df.columns).index("PCT_FROM_52H") + 1) if "PCT_FROM_52H" in calcs_df.columns else len(calcs_df.columns)
        calcs_df.insert(_pos, "PCT_FROM_ATH", _ath["PCT_FROM_ATH"].reindex(calcs_df.index))
    if _ret2y is not None:    # after BETA (the last display column), before the Blocked column
        # shown as a price multiple (last close / close 2 years earlier): +100% -> 2.00x. The workbook keeps %.
        calcs_df["2Y Ret"] = 1.0 + _ret2y["RET_2Y"].reindex(calcs_df.index) / 100.0
    if "TURNOVER_12M" in result.columns:   # median daily traded value over 12 months, Rs crore
        calcs_df["MDTV 12M (Cr)"] = result["TURNOVER_12M"].reindex(calcs_df.index)
    if _no_band is not None:   # numeric underneath (sorts on total hits), shown as "upper / lower"
        calcs_df["Circuit Hits (UC/LC)"] = ml.circuit_hits_keys(result, _no_band).reindex(calcs_df.index)
    _ret2y_flagged = ({t for t, n in _ret2y["RET_2Y_NOTE"].items() if n} if _ret2y is not None else set())
    calcs_df.index.name = "TICKER"
    calcs_df = calcs_df.reset_index()
    # SHARPE_3 = mean Z of the 12M/6M/3M Sharpe windows (not a 3-month Sharpe): label it as such.
    calcs_df = calcs_df.rename(columns={"SHARPE_3": "SHARPE 12/6/3M"})

    if filter_elig == "Eligible only":
        calcs_df = calcs_df[calcs_df["PCT_FROM_52H"] >= -25]
    elif filter_elig == "Disqualified only":
        calcs_df = calcs_df[calcs_df["PCT_FROM_52H"] < -25]

    _held_names = {h["Ticker"] for h in holdings_metrics}
    if _held_only:
        calcs_df = calcs_df[calcs_df["TICKER"].isin(_held_names)]

    calcs_df = ml.filter_tickers_by_search(calcs_df, _search_terms)
    calcs_df = calcs_df.sort_values(
        sort_col, ascending=(sort_col == "RANK"), na_position="last")
    if not _search_terms and not _held_only:
        calcs_df = calcs_df.head(top_n_show)

    # Names blocked from purchase by the current Configuration: greyed out below, with the
    # reason in a "Blocked" column (added only when at least one shown row is blocked).
    calcs_df["Blocked"] = calcs_df["TICKER"].map(purchase_block).fillna("")
    _n_blocked = int((calcs_df["Blocked"] != "").sum())
    if _n_blocked == 0:
        calcs_df = calcs_df.drop(columns=["Blocked"])

    fmt = {c: "{:.3f}" for c in calcs_df.columns
           if c not in ["RANK", "TICKER", "SERIES", "Blocked"]}
    fmt["PCT_FROM_52H"] = "{:.1f}"
    fmt["REL_52H_DD"]   = "{:.1f}"
    if "PCT_FROM_ATH" in fmt: fmt["PCT_FROM_ATH"] = "{:.1f}"
    if "CLENOW_SCORE" in fmt: fmt["CLENOW_SCORE"] = "{:.1f}"
    if "BETA" in fmt: fmt["BETA"] = "{:.2f}"
    if "2Y Ret" in fmt: fmt["2Y Ret"] = "{:.2f}x"
    if "MDTV 12M (Cr)" in fmt: fmt["MDTV 12M (Cr)"] = "{:,.2f}"

    def _style_calcs_base(row):
        _breach = pd.notna(row.get("REL_52H_DD")) and row["REL_52H_DD"] < rel_dd_breach_threshold
        if row.get("TICKER") in _held_names:   # current holdings: green, or red when in Rel 52H DD breach
            return [("background-color:#FDEDEB;" if _breach else "background-color:#E8F5EE;")] * len(row)
        if row.get("Blocked"):
            return ["background-color:#F4F5F8; color:#98A1AE;"] * len(row)
        if pd.notna(row.get("PCT_FROM_52H")) and row["PCT_FROM_52H"] < -25:
            return ["background-color:#FFFFFF; color:#98A1AE;"] * len(row)
        if _breach:
            return ["background-color:#FDEDEB;"] * len(row)
        return [""] * len(row)

    def style_calcs(row):
        styles = list(_style_calcs_base(row))
        if "2Y Ret" in row.index and row.get("TICKER") in _ret2y_flagged:
            # possible split/bonus in the 2-year window: the figure may not be a real return
            styles[row.index.get_loc("2Y Ret")] = "background-color:#FFE0B2; color:#E65100;"
        return styles

    if _held_only:
        _n_missing = len(_held_names - set(result.index))
        st.caption(f"🧺 Current holdings only: {len(calcs_df)} of {len(_held_names)} held name"
                   f"{'' if len(_held_names) == 1 else 's'} shown (Show top N is ignored)"
                   + (f"; {_n_missing} held name{'' if _n_missing == 1 else 's'} not in this universe's ranking."
                      if _n_missing else "."))
        if not _held_names:
            st.info("No current holdings: log a BUY trade on the Tradelog tab.")
    if _search_terms:
        if calcs_df.empty:
            st.info(f"No tickers match “{st.session_state.get('full_rank_search', '').strip()}”"
                    + (f" with Eligibility set to “{filter_elig}” — try “All”." if filter_elig != "All" else "."))
        else:
            st.caption(f"🔎 {len(calcs_df)} ticker{'' if len(calcs_df) == 1 else 's'} matching "
                       f"“{st.session_state.get('full_rank_search', '').strip()}” in the whole universe "
                       f"(Show top N is ignored while searching).")

    st.dataframe(
        calcs_df.style.apply(style_calcs, axis=1).format(fmt, na_rep="—")
        .format(ml.circuit_hits_text, na_rep="No band",
                subset=[c for c in ["Circuit Hits (UC/LC)"] if c in calcs_df.columns]),
        use_container_width=True, hide_index=True, height=600)

    if _clenow is not None:
        st.caption(f"Clenow Score (90-day exp-regression slope × R²) is read from {universe}_rankings.xlsx "
                   f"({_clenow_ts:%d-%b-%y %H:%M}); re-run Sharpe.py to refresh it. "
                   f"Display only — not used in ranking or exits.")
    else:
        st.caption("Clenow Score is not shown: no CLENOW_SCORE column found in this universe's "
                   "rankings workbook (run Sharpe.py).")

    if _ath is not None:
        st.caption(f"% From ATH = last close vs the highest daily close on record (0 at a new high), read from "
                   f"{universe}_rankings.xlsx ({_ath_ts:%d-%b-%y %H:%M}). "
                   f"{int(_ath['PCT_FROM_ATH'].notna().sum())} tickers have one; the rest show — until "
                   f"Sharpe.py has backfilled their history. Display only.")
    else:
        st.caption("% From ATH is not shown: no PCT_FROM_ATH column found in this universe's "
                   "rankings workbook (run Sharpe.py).")

    if _ret2y is not None:
        st.caption(f"2Y Ret = last close ÷ the close 2 years earlier, as a multiple (2.00x = doubled, 0.50x = halved; "
                   f"first close if listed less than "
                   f"2 years ago; blank under ~6 months of history), read from {universe}_rankings.xlsx "
                   f"({_ret2y_ts:%d-%b-%y %H:%M}). {int(_ret2y['RET_2Y'].notna().sum())} tickers have one. "
                   f"Amber = a one-day move of -25% or worse (or 2x or better) lies inside the window, so the "
                   f"figure may be a split/bonus rather than a real return (prices are not adjusted). "
                   f"Display only.")
    else:
        st.caption("2Y Ret is not shown: no RET_2Y column found in this universe's "
                   "rankings workbook (run Sharpe.py).")

    if "TURNOVER_12M" in result.columns:
        st.caption("MDTV 12M (Cr) = median daily traded value (close × volume) in Rs crore over the last 252 "
                   "trading days (all days available if fewer; blank under 20). This is the figure the MDTV "
                   "filter uses.")
    else:
        st.caption("MDTV 12M (Cr) is not shown: the price workbook has no VOLUME sheet.")

    if _no_band is not None:
        st.caption("Circuit Hits (UC/LC) = days in the last 252 that closed at the upper / lower circuit, judged by "
                   "the stock's current price band in STOCKDB.csv (5% if it is not listed there). “No band” = no "
                   "circuit limit. Sorting uses the total of the two.")
    else:
        st.caption("Circuit Hits (UC/LC) is not shown: STOCKDB.csv (price bands) could not be read.")

    if _n_blocked:
        _blk = calcs_df["Blocked"]
        _blk_counts = {
            label: int(_blk.str.contains(key, regex=False).sum())
            for label, key in [("Min CMP", "Min CMP"), ("Min Market Cap", "Min Market Cap"),
                               ("MDTV", "MDTV"), ("Series EQ", "Series "), ("Circuit", "Circuit")]}
        _blk_breakdown = "  |  ".join(f"{k}: {v}" for k, v in _blk_counts.items() if v)
        st.caption(f"⛔ Greyed-out rows are blocked from purchase by the current Configuration "
                   f"(reason in the Blocked column) — {_n_blocked} of {len(calcs_df)} shown rows  |  "
                   f"{_blk_breakdown}")

    st.caption(
        f"Universe: {len(stock_tickers)}  |  "
        f"Eligible: {(result['PCT_FROM_52H'] >= -25).sum()}  |  "
        f"Disqualified: {(result['PCT_FROM_52H'] < -25).sum()}  |  "
        f"Rel_52H_DD < {rel_dd_breach_threshold:.0f}%: {(result['REL_52H_DD'] < rel_dd_breach_threshold).sum()}  |  "
        f"Regime N: {dynamic_n}  |  "
        f"Current holdings (green rows; red if in Rel 52H DD breach): {len(_held_names)}")

# ── TAB 6: CONFIGURATION ─────────────────────────────────────────────────────
with tab_config:
    st.markdown("## Configuration")

    st.markdown("#### Data Source")
    st.selectbox("Input File", _cfg_files, key="cfg_file")

    st.divider()
    st.markdown("#### Capital & Sizing")
    st.number_input("Portfolio Capital (INR)", min_value=100_000,
                    step=100_000, format="%d", key="cfg_capital")

    pc1, pc2 = st.columns(2)
    with pc1:
        st.number_input("Min Positions", min_value=3, max_value=10,
                        step=1, format="%d", key="cfg_min_n")
    with pc2:
        st.number_input("Max Positions", min_value=15, max_value=30,
                        step=1, format="%d", key="cfg_max_n")

    st.markdown(f"**Rs {max_position_size_inr:,.0f}**  Max Position Size (INR) "
                f"*({max_wt_pct:.1f}% of capital)*")
    st.caption("Auto-computed as Portfolio Capital ÷ Max Positions. This is the hard "
               "cap on capital allocated to any single position — used by both the "
               "dashboard's position sizing and Sharpe.py.")

    st.divider()
    st.markdown("#### MDTV Liquidity Filter")
    st.number_input("Min Median Daily Turnover (₹ Cr)",
                    min_value=0.0, max_value=10.0, step=0.25, format="%.2f",
                    key="cfg_min_turnover",
                    help="Stocks must have median daily turnover (price × volume) "
                         "at or above this threshold over the last 12 months to be eligible. "
                         "Set to 0 to disable.")

    if volume_df is not None:
        _n_pass_12m = int((result.get("TURNOVER_12M", pd.Series(dtype=float)) >= min_turnover_cr).sum())
        _n_total    = len(result)
        st.caption(f"✅ Volume data available | 12M pass: {_n_pass_12m}/{_n_total}")
    else:
        st.caption("⚠️ No VOLUME sheet in data file — MDTV filter inactive. "
                   "Run `update_stock_price.py` with latest version to add volume data.")

    st.divider()
    st.markdown("#### Min CMP Filter")
    st.number_input("Min Current Market Price (₹)",
                    min_value=0, max_value=1000, step=1, format="%d",
                    key="cfg_min_cmp",
                    help="Blocks stocks priced below this from NEW entries only. "
                         "Currently held positions are never force-exited if their price "
                         "drops below it. Set to 0 to disable.")
    if min_cmp and min_cmp > 0 and "CMP_ELIGIBLE" in result.columns:
        _n_cmp_pass = int(result["CMP_ELIGIBLE"].sum())
        st.caption(f"ℹ️ {_n_cmp_pass}/{len(result)} stocks currently pass (price >= ₹{min_cmp:.0f})")

    st.divider()
    st.markdown("#### Min Market Cap Filter")
    st.number_input("Min Market Cap (₹ Cr)",
                    min_value=0, max_value=2_000_000, step=50, format="%d",
                    key="cfg_min_market_cap",
                    help="Blocks stocks with market cap below this from NEW entries only "
                         "(sourced from STOCKDB.csv). Currently held positions are never "
                         "force-exited if their market cap drops below it. A ticker missing "
                         "from STOCKDB.csv also fails this filter. Set to 0 to disable.")
    if min_market_cap and min_market_cap > 0 and "MCAP_ELIGIBLE" in result.columns:
        _n_mcap_pass = int(result["MCAP_ELIGIBLE"].sum())
        st.caption(f"ℹ️ {_n_mcap_pass}/{len(result)} stocks currently pass "
                   f"(market cap >= ₹{min_market_cap:.0f} Cr)")

    st.divider()
    st.markdown("#### Universe Eligibility Filters")

    st.toggle("Restrict to Series EQ only",
              key="cfg_eq_series_filter",
              help="When enabled, only stocks in the NSE 'EQ' (rolling settlement) series are "
                   "included in rankings. Non-EQ series stocks (e.g. BE / Trade-for-Trade) are "
                   "excluded. Stocks not found in STOCKDB.csv default to EQ.")

    st.toggle("Circuit Hit Frequency Filter",
              key="cfg_circuit_filter_enabled",
              help="When enabled, stocks that close at their upper or lower circuit limit too "
                   "frequently are excluded from rankings. Uses STOCKDB.csv for band limits.")

    if st.session_state.cfg_circuit_filter_enabled:
        st.number_input(
            "Max Circuit Hit Days (in 252 trading days)",
            min_value=5, max_value=100, step=5, format="%d",
            key="cfg_circuit_threshold",
            help="Stocks that closed at their upper or lower circuit limit on >= this many days "
                 "in the past 252 trading days will be excluded from rankings. Default: 20.")
        # Show how many stocks currently exceed the threshold
        stockdb_csv_path = SCRIPT_DIR / "STOCKDB.csv"
        if stockdb_csv_path.exists():
            try:
                _c_df = ml.compute_circuit_hits(
                    prices_df, stock_tickers, str(stockdb_csv_path), lookback_period=252)
                _n_excluded = int((_c_df["TOTAL_CIRCUIT_HITS"] >= circuit_threshold).sum())
                st.caption(f"ℹ️ {_n_excluded} stocks currently exceed the {circuit_threshold}-day "
                           f"threshold and will be excluded from rankings.")
            except Exception:
                pass

    st.divider()
    st.markdown("#### Relative 52H Drawdown Exit")
    st.caption("Additive Spread Approach: Rel_52H_DD = Stock's % distance from its 52W high "
               "minus the benchmark's % distance from its 52W high. A held stock whose "
               "Rel_52H_DD falls below the threshold below is flagged REL_DD_BREACH in the "
               "Actions Monitor (respects the 28-day hold lock).")
    st.number_input(
        "Rel_52H_DD Breach Threshold (%)",
        min_value=-50, max_value=0, step=1, format="%d",
        key="cfg_rel_dd_breach_threshold",
        help="A held stock is flagged REL_DD_BREACH when its Rel_52H_DD (stock's 52H-high "
             "distance minus benchmark's) falls below this value. Default: -20.")

    st.divider()
    st.markdown("#### Rank-Drop Exit")
    st.number_input(
        "Rank Buffer (exit rank threshold)",
        min_value=1, max_value=5000, step=5, format="%d",
        key="cfg_hold_rank_buffer",
        help="A held stock whose rank falls beyond this value is flagged for exit once "
             "the 28-day hold lock has passed. Entered manually — it does not scale "
             "with Max Positions. Shared with Sharpe.py once saved. Default: 50.")

    st.divider()
    st.markdown("#### Regime Score Band")
    st.caption("Lower and upper limits of the regime score. Below the lower limit no new buys "
               "are made (exits still run). The target number of holdings scales linearly with "
               "the score and reaches Max Positions at the upper limit.")
    rb1, rb2 = st.columns(2)
    with rb1:
        st.number_input(
            "Lower limit — entry gate", min_value=0.0, max_value=1.0, step=0.05, format="%.2f",
            key="cfg_regime_entry_threshold",
            help="Regime score below this blocks new buys. Default: 0.40.")
    with rb2:
        st.number_input(
            "Upper limit — full-size score", min_value=0.05, max_value=1.0, step=0.05, format="%.2f",
            key="cfg_regime_full_score",
            help="Regime score at which the target N reaches Max Positions. Default: 0.75.")
    if not _regime_band_ok:
        st.warning(f"The lower limit must not exceed the upper limit — using the defaults "
                   f"({ml.DEFAULT_NEW_ENTRY_THRESHOLD:g} / {ml.DEFAULT_DYN_N_FULL_SCORE:g}) "
                   f"until this is fixed.")
    else:
        st.caption(f"Active band: **{NEW_ENTRY_THRESHOLD:g} – {DYN_N_FULL_SCORE:g}**  "
                   f"(regime score now {regime_score:.2f} → {dynamic_n} holdings, "
                   f"{'new buys allowed' if allow_new else 'no new buys'}). "
                   f"Shared with Sharpe.py once saved.")

    st.toggle("Compute regime score on the liquidity-filtered universe",
              key="cfg_regime_filtered_universe",
              help="Off (default): the four regime signals measure the whole universe. On: they measure "
                   "only stocks that pass the MDTV, Min CMP and Min Market Cap filters above (disabled "
                   "filters pass everything). Ranking, entries and exits are unchanged either way.")
    if "filtered_universe_n" in regime_detail:
        st.caption(
            f"ℹ️ Whole universe ({regime_detail['whole_universe_n']} stocks): "
            f"score {regime_detail['whole_score']:.2f} → {regime_detail['whole_dynamic_n']} holdings, "
            f"{'new buys allowed' if regime_detail['whole_allow_new'] else 'no new buys'}  |  "
            f"Filtered ({regime_detail['filtered_universe_n']} stocks): "
            f"score {regime_detail['filtered_score']:.2f} → {regime_detail['filtered_dynamic_n']} holdings, "
            f"{'new buys allowed' if regime_detail['filtered_allow_new'] else 'no new buys'}. "
            f"In use: **{regime_detail['regime_universe']}**.")

    st.divider()
    st.markdown("#### Strategy Parameters (Read-only)")

    for k, v in params.items():
        st.markdown(f"**{k}:** `{v}`")

    st.divider()
    st.markdown("#### Persist Configuration")
    st.caption("Save current settings to `dashboard_config.json` so they persist across "
               "browser refreshes and server restarts. Sharpe.py will also use these settings.")

    _save_cols = st.columns([1, 3])
    with _save_cols[0]:
        if st.button("Save Configuration", type="primary", use_container_width=True):
            _current_cfg = {
                "file":                   st.session_state.cfg_file,
                "capital":                st.session_state.cfg_capital,
                "min_n":                  int(st.session_state.cfg_min_n),
                "max_n":                  int(st.session_state.cfg_max_n),
                "min_turnover":           float(st.session_state.cfg_min_turnover),
                "min_cmp":                float(st.session_state.cfg_min_cmp),
                "min_market_cap":         float(st.session_state.cfg_min_market_cap),
                "eq_series_filter":       st.session_state.cfg_eq_series_filter,
                "circuit_filter_enabled": st.session_state.cfg_circuit_filter_enabled,
                "circuit_threshold":      int(st.session_state.cfg_circuit_threshold),
                "rel_dd_breach_threshold": int(st.session_state.cfg_rel_dd_breach_threshold),
                "hold_rank_buffer":       int(st.session_state.cfg_hold_rank_buffer),
                "regime_entry_threshold": float(NEW_ENTRY_THRESHOLD),   # validated band (see ml.regime_band)
                "regime_full_score":      float(DYN_N_FULL_SCORE),
                "regime_on_filtered_universe": bool(st.session_state.cfg_regime_filtered_universe),
            }
            try:
                _saved_path = ml.save_config(_current_cfg, str(SCRIPT_DIR))
                st.success(f"✅ Configuration saved to `{_saved_path.name}`")
            except Exception as _e:
                st.error(f"❌ Failed to save: {_e}")
    with _save_cols[1]:
        _cfg_path = SCRIPT_DIR / ml.CONFIG_FILENAME
        if _cfg_path.exists():
            _mod_time = datetime.datetime.fromtimestamp(_cfg_path.stat().st_mtime)
            st.caption(f"📄 Last saved: {_mod_time.strftime('%d-%b-%Y %H:%M')}  •  "
                       f"Path: `{_cfg_path.name}`")
        else:
            st.caption("⚠️ No saved config found — using defaults. Click Save to persist.")

    st.divider()
    st.caption("Sharpe Momentum Strategy v3.0 — Dynamic Regime")
    st.info("Changes to settings take effect immediately on the next rerun. "
            "Click **Save Configuration** to persist them across sessions and share with Sharpe.py.")

# ── TAB 7: PERFORMANCE TRACKER ────────────────────────────────────────────────
with tab_perf:
    st.markdown("## Performance Tracker")
    _eq_file = SCRIPT_DIR / f"{universe}_equity_history.json"
    if _eq_file.exists():
        with open(_eq_file, "r") as _f:
            _eq_data = json.load(_f)
    else:
        _eq_data = []

    if len(_eq_data) >= 2:
        _eq_df = pd.DataFrame(_eq_data)
        _eq_df["date"] = pd.to_datetime(_eq_df["date"]).dt.normalize()
        _eq_df = _eq_df.sort_values("date").reset_index(drop=True)
        # 50-trading-day SMA of the portfolio NAV: the value saved on each entry by Sharpe.py
        # (computed here for any entry that predates the field). Same helper as Sharpe.py.
        _eq_df["nav_sma50"] = ml.nav_sma_resolved(sorted(_eq_data, key=lambda r: r["date"]))

        # Summary metrics
        _port_nav = _eq_df["portfolio_nav"].iloc[-1]
        _bench_nav = _eq_df["benchmark_nav"].iloc[-1]
        _port_ret_total = (_port_nav / 100.0 - 1.0) * 100
        _bench_ret_total = (_bench_nav / 100.0 - 1.0) * 100
        _alpha = _port_ret_total - _bench_ret_total
        _n_days = len(_eq_df)

        # Max Drawdown
        _eq_df["port_peak"] = _eq_df["portfolio_nav"].cummax()
        _eq_df["port_dd"] = (_eq_df["portfolio_nav"] / _eq_df["port_peak"] - 1.0) * 100
        _max_dd = _eq_df["port_dd"].min()

        _eq_df["bench_peak"] = _eq_df["benchmark_nav"].cummax()
        _eq_df["bench_dd"] = (_eq_df["benchmark_nav"] / _eq_df["bench_peak"] - 1.0) * 100
        _bench_max_dd = _eq_df["bench_dd"].min()

        # Tracking days
        _start_date = _eq_df["date"].iloc[0].strftime("%d-%b-%Y")
        _end_date = _eq_df["date"].iloc[-1].strftime("%d-%b-%Y")

        # Metric cards
        pm1, pm2, pm3, pm4 = st.columns([1.0, 1.0, 0.7, 1.9])
        with pm1:
            _port_color = "#067647" if _port_ret_total >= 0 else "#B42318"
            st.markdown(
                f"<div style='background-color:#F4F5F8; border-radius:8px; padding:7px 14px;'>"
                f"<p style='font-size:14px; color:#5E6878; margin:0 0 1px 0; line-height:1.3;'>Portfolio NAV</p>"
                f"<p style='font-size:19px; font-weight:700; margin:0; white-space:nowrap; color:{_port_color};'>"
                f"{_port_nav:.2f} <span style='font-size:13px;'>({_port_ret_total:+.2f}%)</span></p>"
                f"</div>", unsafe_allow_html=True)
        with pm2:
            _bench_color = "#067647" if _bench_ret_total >= 0 else "#B42318"
            st.markdown(
                f"<div style='background-color:#F4F5F8; border-radius:8px; padding:7px 14px;'>"
                f"<p style='font-size:14px; color:#5E6878; margin:0 0 1px 0; line-height:1.3;'>Benchmark NAV</p>"
                f"<p style='font-size:19px; font-weight:700; margin:0; white-space:nowrap; color:{_bench_color};'>"
                f"{_bench_nav:.2f} <span style='font-size:13px;'>({_bench_ret_total:+.2f}%)</span></p>"
                f"</div>", unsafe_allow_html=True)
        with pm3:
            _alpha_color = "#067647" if _alpha >= 0 else "#B42318"
            st.markdown(
                f"<div style='background-color:#F4F5F8; border-radius:8px; padding:7px 14px;'>"
                f"<p style='font-size:14px; color:#5E6878; margin:0 0 1px 0; line-height:1.3;'>Alpha</p>"
                f"<p style='font-size:19px; font-weight:700; margin:0; white-space:nowrap; color:{_alpha_color};'>"
                f"{_alpha:+.2f}%</p>"
                f"</div>", unsafe_allow_html=True)
        with pm4:
            st.markdown(
                f"<div style='background-color:#F4F5F8; border-radius:8px; padding:7px 14px;'>"
                f"<p style='font-size:14px; color:#5E6878; margin:0 0 1px 0; line-height:1.3;'>Max Drawdown</p>"
                f"<p style='font-size:19px; font-weight:700; margin:0; white-space:nowrap; color:#B42318;'>"
                f"Port: {_max_dd:.2f}% | Bench: {_bench_max_dd:.2f}%</p>"
                f"</div>", unsafe_allow_html=True)

        st.markdown("")

        # Risk and return metrics (shared with the webapp: ml.performance_metric_rows)
        _tones = {"pos": "color:#067647;", "neg": "color:#B42318;", "": ""}
        for _row in ml.performance_metric_rows(_eq_data):
            for _col, _b in zip(st.columns(4), _row):
                with _col:
                    st.markdown(
                        f"<div title='{html.escape(_b['help'], quote=True)}' "
                        f"style='background-color:#F4F5F8; border-radius:8px; padding:7px 14px; margin-bottom:8px;'>"
                        f"<p style='font-size:14px; color:#5E6878; margin:0 0 1px 0; line-height:1.3;'>{_b['label']}</p>"
                        f"<p style='font-size:19px; font-weight:700; margin:0; white-space:nowrap; overflow:hidden; "
                        f"text-overflow:ellipsis; {_tones[_b['tone']]}'>{_b['value']} "
                        f"<span style='font-size:12px; font-weight:500; color:#5E6878;'>{_b['sub']}</span></p>"
                        f"</div>", unsafe_allow_html=True)
        st.caption(ml.PERF_METRICS_NOTE)

        # Equity Curve Chart — custom HTML/SVG component (equity_chart.py),
        # daily resolution with a hover crosshair + per-series tooltip.
        # Days computed via the equal-weight fallback (a held ticker was
        # missing a synced qty) or recorded before the qty-weighting fix
        # are flagged with a small dot on the portfolio line.
        equity_chart.render_equity_curve(_eq_df)

        st.caption(
            f"📊 Tracking since {_start_date}  |  {_n_days} day(s) recorded  |  "
            f"Latest: {_end_date}  |  "
            f"Portfolio includes cash drag (uninvested portion earns 6% p.a.)")

        # Daily Details Table (collapsible)
        with st.expander("Daily NAV Details", expanded=False):
            _detail_df = _eq_df[["date", "portfolio_nav", "benchmark_nav", "nav_sma50",
                                 "portfolio_ret", "benchmark_ret",
                                 "n_held", "invested_frac"]].copy()
            _detail_df["date"] = _detail_df["date"].dt.strftime("%d-%b-%Y")
            _detail_df["portfolio_ret"] = (_detail_df["portfolio_ret"] * 100).round(3)
            _detail_df["benchmark_ret"] = (_detail_df["benchmark_ret"] * 100).round(3)
            _detail_df["invested_frac"] = (_detail_df["invested_frac"] * 100).round(1)
            _detail_df["nav_sma50"] = _detail_df["nav_sma50"].round(2)
            _detail_df.columns = ["Date", "Port NAV", "Bench NAV", "NAV 50D SMA",
                                  "Port Ret %", "Bench Ret %",
                                  "# Held", "Invested %"]
            st.dataframe(_detail_df, use_container_width=True, hide_index=True)

    elif len(_eq_data) == 1:
        st.info(
            f"📅 Tracking started on {_eq_data[0]['date']}. "
            f"The equity curve chart will appear after 2+ days of data. "
            f"Run `Sharpe.py` again tomorrow!")
    else:
        st.warning(
            "⚠️ No equity history found. Run `Sharpe.py` once to initialise "
            "the performance tracker. The system will start recording daily NAVs "
            "from that point forward.")

# ── TAB 8: CO-RELATION MATRIX ─────────────────────────────────────────────────
with tab_corr:
    st.markdown("## Co-relation Matrix")
    _corr_html, _corr_msg = corr_matrix.render(prices_df, list(ledger.keys()))
    if _corr_msg:
        st.info(_corr_msg)
    else:
        st.markdown(f"<style>{corr_matrix.CSS}</style>", unsafe_allow_html=True)
        st.markdown(_corr_html, unsafe_allow_html=True)

# ── TAB 9: DESCRIPTION ────────────────────────────────────────────────────────
# Text lives in strategy_description.py (shared with the Flask webapp); the figures that depend on
# Configuration are filled in from the ACTIVE settings above, so they follow unsaved edits too.
with tab_desc:
    st.markdown("## Description")
    st.caption("How the strategy works: scoring, filters, regime score, position sizing, exits and "
               "configuration. Figures marked as current come from the Configuration tab.")
    _desc_cfg = {
        "file": selected_file, "capital": capital, "min_n": MIN_N, "max_n": MAX_N,
        "min_turnover": min_turnover_cr, "min_cmp": min_cmp, "min_market_cap": min_market_cap,
        "eq_series_filter": eq_series_filter, "circuit_filter_enabled": circuit_filter_enabled,
        "circuit_threshold": circuit_threshold, "rel_dd_breach_threshold": rel_dd_breach_threshold,
        "hold_rank_buffer": hold_rank_buffer,
        "regime_entry_threshold": NEW_ENTRY_THRESHOLD, "regime_full_score": DYN_N_FULL_SCORE,
        "regime_on_filtered_universe": regime_filtered_universe,
    }
    for _sec in sd.build_sections(_desc_cfg, live={"regime_score": regime_score, "dynamic_n": dynamic_n,
                                                   "allow_new": allow_new}):
        with st.expander(_sec["title"], expanded=True):
            st.markdown(sd.section_markdown(_sec))

# ── ACTIONS ───────────────────────────────────────────────────────────────────
st.divider()
st.markdown("## Actions")
ac1, ac2 = st.columns(2)
with ac1:
    if st.button("Refresh Rankings", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
with ac2:
    out_candidates = [
        SCRIPT_DIR / f"{universe}_rankings.xlsx",
        SCRIPT_DIR / "N750_rankings.xlsx",
        SCRIPT_DIR / "NSEAll_rankings.xlsx",
    ]
    out_path = next((p for p in out_candidates if p.exists()), None)
    if out_path:
        with open(out_path, "rb") as f:
            st.download_button(
                f"Download Rankings Excel ({out_path.name})", f.read(),
                file_name=out_path.name,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True)
    else:
        st.info("Run `Sharpe.py` to generate the Excel output first.")
