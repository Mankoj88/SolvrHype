"""
Implementation-shortfall bookkeeping (logging/reporting only).

Nothing in this module may be read by an entry, exit, sizing or order decision.

Sign convention: a COST is POSITIVE for buys and sells alike.
    buy : (fill - ref) / ref * 1e4
    sell: (ref - fill) / ref * 1e4
A negative value means the fill was better than the reference.

Two references per fill:
  * decision price  — the price the strategy actually used to decide
                      (entry: signal.price = close of the last CLOSED 5m
                      candle; exit: current_price from all_mids).
                      Decision TIME is the wall clock when the bot decided
                      (entry: signal.decided_at_ms; exit: all_mids fetch time).
                      For entries the candle's close time is kept separately
                      (entry_price_candle_close_utc); a candle's open time is
                      never used as a decision time.
                      Shortfall vs this = TOTAL cost incl. the bot's own delay.
  * book mid        — top-of-book mid from an l2Book snapshot near send time.
                      Shortfall vs this = EXECUTION cost; it splits into
                      half-spread (crossing) + slippage (the remainder).

Book timing: "before_send" snapshots are taken just before the order.
Stop-loss closes take NO snapshot (a stop must never wait), so their book,
execution-cost and half-spread columns stay empty; their total cost vs the
decision price is still recorded.
"""
from datetime import datetime, timezone
from typing import Optional

BOOK_BEFORE_SEND = "before_send"

# Whitelist of the v4 cost columns (also used to build the INSERT safely).
ENTRY_COST_COLUMNS = (
    "entry_decision_px", "entry_decision_time_utc", "entry_price_candle_close_utc",
    "entry_send_time_utc",
    "entry_book_bid", "entry_book_ask", "entry_book_mid", "entry_book_time_utc",
    "entry_book_fetch_ms", "entry_book_timing",
    "entry_fill_px",
    "entry_is_decision_bps", "entry_is_book_bps", "entry_half_spread_bps",
)
EXIT_COST_COLUMNS = (
    "exit_decision_px", "exit_decision_time_utc", "exit_send_time_utc",
    "exit_book_bid", "exit_book_ask", "exit_book_mid", "exit_book_time_utc",
    "exit_book_fetch_ms", "exit_book_timing",
    "exit_fill_px",
    "exit_is_decision_bps", "exit_is_book_bps", "exit_half_spread_bps",
)
COST_COLUMNS = ENTRY_COST_COLUMNS + EXIT_COST_COLUMNS


def ms_to_iso(ms: Optional[int]) -> Optional[str]:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _valid_px(x) -> bool:
    try:
        return x is not None and float(x) > 0
    except (TypeError, ValueError):
        return False


def shortfall_bps(is_buy: bool, fill_px, ref_px) -> Optional[float]:
    """Implementation shortfall in bps; cost positive for buys and sells."""
    if not (_valid_px(fill_px) and _valid_px(ref_px)):
        return None
    fill_px, ref_px = float(fill_px), float(ref_px)
    raw = (fill_px - ref_px) / ref_px * 1e4
    return raw if is_buy else -raw


def half_spread_bps(bid, ask) -> Optional[float]:
    if not (_valid_px(bid) and _valid_px(ask)):
        return None
    bid, ask = float(bid), float(ask)
    if ask < bid:
        return None  # crossed/garbled book — don't record nonsense
    mid = (bid + ask) / 2
    return (ask - bid) / 2 / mid * 1e4


def vwap(fills: list) -> Optional[float]:
    """VWAP of [(size, px), ...]; None if nothing usable."""
    num = den = 0.0
    for sz, px in fills or []:
        try:
            sz, px = abs(float(sz)), float(px)
        except (TypeError, ValueError):
            continue
        if sz > 0 and px > 0:
            num += sz * px
            den += sz
    return num / den if den > 0 else None


def filled_from_response(result) -> list:
    """[(totalSz, avgPx)] from an SDK order response; [] if none/garbled."""
    out = []
    try:
        for s in result["response"]["data"]["statuses"]:
            f = s.get("filled") if isinstance(s, dict) else None
            if f:
                out.append((float(f["totalSz"]), float(f["avgPx"])))
    except Exception:
        return []
    return out


def row_is_short(row: dict) -> bool:
    return str(row.get("side") or "").startswith("short")


def row_net_pnl(row: dict) -> tuple:
    """Net P&L (USD, after fees) of one trades row, and its source.

    'fills'  : live row with a recorded entry fill (entry_price = avgPx on the
               live path) and exit fill (exit_fill_px) → from fills.
    'logged' : fallback to logged pnl_usd minus fees_usd. From schema v5 on
               pnl_usd is computed from the exit fill VWAP (so both paths agree);
               on older rows it came from the decision mid and excludes exit
               slippage.
    Funding is not in the trades table; the weekly report adds it from the
    exchange's funding history where available.
    """
    fees = float(row.get("fees_usd") or 0.0)
    entry, exit_fill = row.get("entry_price"), row.get("exit_fill_px")
    size = row.get("size_coin")
    if row.get("run_mode") == "live" and _valid_px(entry) and _valid_px(exit_fill) and size:
        sign = -1.0 if row_is_short(row) else 1.0
        return sign * (float(exit_fill) - float(entry)) * float(size) - fees, "fills"
    return float(row.get("pnl_usd") or 0.0) - fees, "logged"


def _leg(prefix: str, is_buy: bool, decision_px, decision_time_ms, send_time_ms,
         book: Optional[dict], fill_px, candle_close_ms=None) -> dict:
    book = book or {}
    bid, ask, mid = book.get("bid"), book.get("ask"), book.get("mid")
    timing = book.get("timing")
    d = {
        f"{prefix}_book_bid": bid,
        f"{prefix}_book_ask": ask,
        f"{prefix}_book_mid": mid,
        f"{prefix}_book_time_utc": ms_to_iso(book.get("time_ms")),
        f"{prefix}_book_fetch_ms": book.get("fetch_ms"),
        f"{prefix}_book_timing": timing if book else None,
        f"{prefix}_send_time_utc": ms_to_iso(send_time_ms),
        f"{prefix}_fill_px": float(fill_px) if _valid_px(fill_px) else None,
        f"{prefix}_half_spread_bps": half_spread_bps(bid, ask),
        f"{prefix}_is_book_bps": shortfall_bps(is_buy, fill_px, mid),
    }
    d[f"{prefix}_decision_px"] = float(decision_px) if _valid_px(decision_px) else None
    d[f"{prefix}_decision_time_utc"] = ms_to_iso(decision_time_ms)
    d[f"{prefix}_is_decision_bps"] = shortfall_bps(is_buy, fill_px, decision_px)
    if prefix == "entry":
        d["entry_price_candle_close_utc"] = ms_to_iso(candle_close_ms)
    return d


def entry_cost(is_long: bool, decision_px, decision_time_ms, send_time_ms,
               book: Optional[dict], fill_px, candle_close_ms=None) -> dict:
    """Entry leg: a long entry is a buy, a short entry is a sell.
    decision_time_ms = wall clock of the decision; candle_close_ms = close time
    of the candle the decision price came from (if any)."""
    return _leg("entry", is_long, decision_px, decision_time_ms, send_time_ms, book,
                fill_px, candle_close_ms)


def exit_cost(is_long: bool, decision_px, decision_time_ms, send_time_ms,
              book: Optional[dict], fill_px) -> dict:
    """Exit leg: closing a long is a sell, closing a short is a buy."""
    return _leg("exit", not is_long, decision_px, decision_time_ms, send_time_ms, book, fill_px)
