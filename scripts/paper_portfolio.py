"""Paper trader: several strategies side by side, each with its own virtual USD 1,000.

NO REAL MONEY. It reads Hyperliquid's public API only: no private key, no account, no order endpoint, and no import from
strategy/ or execution/. Fills are simulated at the live best bid/ask plus the taker fee; funding uses the rates paid.

Books (docs/backtest_experiments.md has their backtests):
  four_sleeves     trend channel, funding, taker flow and low volatility; dollar and BTC-beta neutral (amendment 21, T1)
  carry_momentum   funding carry + momentum, dollar neutral (amendment 18, S1)
  regime_momentum  long the 5 strongest coins while BTC is above its 100-day mean (amendment 21, T2); control: it lost since 2024

carry_momentum, once a day after 00:00 UTC:
  universe  50 most traded perps by 30-day median volume (>= USD 250k, 60+ days of history)
  signals   funding carry (7/14/30 days), momentum (7/14/30 days, last day skipped), and the 14-day pair combined
  book      best fifth long, worst fifth short per signal, equal value each side; mean of the 7 signals and last 7 days
State and history: one SQLite file per book in data/. A second run on the same UTC day changes nothing.

Usage: python scripts/paper_portfolio.py [--dry] [--status] [--capital 1000]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_binance  # noqa: E402
import paper_books  # noqa: E402

API = "https://api.hyperliquid.xyz/info"          # always mainnet, read-only
DB = Path(os.getenv("PAPER_DB", Path(__file__).resolve().parents[1] / "data" / "paper_portfolio.db"))
DAY = 86_400_000
FEE, MIN_ORDER, TOP, MIN_VOL, MIN_AGE, SLEEVES = 4.5e-4, 10.0, 50, 2.5e5, 60, 7
NOT_CRYPTO = {"PAXG", "XAUT", "USDC", "USDT", "USDE", "FDUSD", "TUSD", "EUR"}
BOOKS = {"four_sleeves": "Empat sinyal", "carry_momentum": "Funding + momentum", "regime_momentum": "Momentum + tren BTC"}
HIST, FUND_DAYS = 130, 62                           # days of Hyperliquid candles and funding
MAX_DD = 0.25                                       # the report turns into a STOP warning beyond this drawdown


# ---------------------------------------------------------------- rules (pure functions, tested against the backtest)
def universe(qv: pd.DataFrame) -> pd.DataFrame:
    """qv: daily dollar volume, NaN before listing. True where the coin is in the universe at that day's close."""
    med = qv.fillna(0).rolling(30).median().where((qv.notna().cumsum() >= MIN_AGE) & qv.notna())
    return med.where(med > MIN_VOL).rank(axis=1, ascending=False, method="first") <= TOP


def fifths(sig: pd.Series) -> pd.Series:
    x = sig.dropna().sort_values(kind="stable")
    n, w = len(x) // 5, pd.Series(0.0, sig.index)
    if len(x) >= 20:
        w[x.index[-n:]], w[x.index[:n]] = 0.5 / n, -0.5 / n
    return w


def day_target(close: pd.DataFrame, fund: pd.DataFrame, members: list[str]) -> pd.Series:
    """close, fund: daily rows up to and including the decision day. Weights sum to 0; gross at most 1."""
    c, f, sig = close[members], fund[members], {}
    for n in (7, 14, 30):
        g = f.iloc[-n:]
        sig["carry", n] = -g.mean().where(g.notna().sum() >= n - 2)
        sig["mom", n] = c.iloc[-2] / c.iloc[-1 - n] - 1
    sig["combo", 14] = (sig["carry", 14].rank(pct=True) + sig["mom", 14].rank(pct=True)) / 2
    return sum(fifths(s) for s in sig.values()) / len(sig)


def target(close: pd.DataFrame, qv: pd.DataFrame, fund: pd.DataFrame) -> pd.Series:
    """Mean of the last SLEEVES daily target sets."""
    u, out = universe(qv), pd.Series(0.0, close.columns)
    for k in range(SLEEVES):
        end = len(close) - k
        m = list(u.columns[u.iloc[end - 1]])
        if len(m) >= 20:
            out = out.add(day_target(close.iloc[:end], fund.iloc[:end], m), fill_value=0)
    return out / SLEEVES


def orders(qty: dict, tgt: pd.Series, equity: float, mid: dict) -> dict:
    """Dollar change per coin. Orders under MIN_ORDER are skipped unless they close a position completely."""
    out = {}
    for s in sorted(set(qty) | set(tgt.index[tgt != 0])):
        want, have = float(tgt.get(s, 0.0)) * equity, qty.get(s, 0.0) * mid[s]
        d = want - have
        if (want == 0 and have != 0) or abs(d) >= MIN_ORDER:
            out[s] = d
    return out


# ---------------------------------------------------------------- data
def post(body: dict, weight: float):
    for i in range(8):
        try:
            r = requests.post(API, json=body, timeout=30)
            if r.status_code == 200:
                time.sleep(weight * 60 / 1000)      # stay under 1,200 weight a minute
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"Hyperliquid API failed: {body.get('type')}")


def candles(coin: str, today: int) -> pd.DataFrame:
    j = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d", "startTime": today - HIST * DAY, "endTime": today - 1}}, 22)
    d = pd.DataFrame([(x["t"], float(x["c"]), float(x["v"])) for x in j if x["t"] < today and float(x["v"]) > 0], columns=["t", "c", "v"])
    return d.set_index("t")


def funding(coin: str, start: int, end: int) -> pd.Series:
    out, t = [], start
    while t < end:
        j = post({"type": "fundingHistory", "coin": coin, "startTime": t, "endTime": end}, 45)
        out += [(x["time"], float(x["fundingRate"])) for x in j]
        if len(j) < 500:
            break
        t = j[-1]["time"] + 1
    return pd.Series(dict(out), dtype=float)


def fetch(today: int, held: list[str], extra=()):
    """extra: coins another book needs funding for."""
    meta, ctx = post({"type": "metaAndAssetCtxs"}, 20)
    live = {u["name"]: c for u, c in zip(meta["universe"], ctx) if not u.get("isDelisted")}
    names = [n for n, c in live.items() if (float(c["dayNtlVlm"]) > 5e4 and n not in NOT_CRYPTO) or n in held or n in extra]
    names += [n for n in held if n not in live]
    K = {n: candles(n, today) for n in names}
    days = range(today - HIST * DAY, today, DAY)
    close = pd.DataFrame({n: k.c for n, k in K.items()}).reindex(days)
    qv = pd.DataFrame({n: k.c * k.v for n, k in K.items()}).reindex(days)
    u = universe(qv).iloc[-SLEEVES:].any()
    fund, raw = {}, {}
    for n in sorted(set(u.index[u]) | set(held) | (set(extra) & set(K))):
        raw[n] = funding(n, today - FUND_DAYS * DAY, today + DAY)
        t = (raw[n].index.to_numpy() + 1_800_000) // 3_600_000 * 3_600_000       # stamps are a few ms late
        fund[n] = raw[n].groupby(t // DAY * DAY).sum()
        raw[n].index = t
    fund = pd.DataFrame(fund).reindex(days).reindex(columns=close.columns)
    return close.ffill(limit=2), qv, fund, raw, live


def book(coin: str):
    b, a = post({"type": "l2Book", "coin": coin}, 2)["levels"]
    return b, a


def fill_price(levels: list, usd: float) -> float:
    """Average price of a market order of this size, walking the visible book."""
    left, qty = usd, 0.0
    for x in levels:
        p, s = float(x["px"]), float(x["sz"])
        take = min(left, p * s)
        qty, left = qty + take / p, left - take
        if left <= 1e-9:
            return usd / qty
    raise RuntimeError("order larger than the visible book")


# ---------------------------------------------------------------- state
def db_path(name: str) -> Path:
    return DB if name == "carry_momentum" else DB.with_name(f"paper_{name}.db")


def connect(name: str = "carry_momentum") -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path(name))
    con.executescript("""
      CREATE TABLE IF NOT EXISTS runs(day INTEGER PRIMARY KEY, ts INTEGER, equity REAL, cash REAL, gross REAL, longs INTEGER,
        shorts INTEGER, turnover REAL, fees REAL, spread REAL, funding REAL);
      CREATE TABLE IF NOT EXISTS positions(coin TEXT PRIMARY KEY, qty REAL);
      CREATE TABLE IF NOT EXISTS trades(ts INTEGER, coin TEXT, qty REAL, px REAL, mid REAL, fee REAL);""")
    bad = con.execute("SELECT day, longs, shorts FROM runs WHERE typeof(longs)='blob' OR typeof(shorts)='blob'").fetchall()
    if bad:                                                         # counts the first release (2026-12-30) stored as bytes
        n = lambda v: int.from_bytes(v, "little") if isinstance(v, bytes) else v
        with con:
            con.executemany("UPDATE runs SET longs=?, shorts=? WHERE day=?", [(n(a), n(b), d) for d, a, b in bad])
    return con


def report(con, name: str = "carry_momentum") -> str:
    r = pd.read_sql("SELECT * FROM runs ORDER BY day", con)
    if r.empty:
        return f"{BOOKS[name]}: belum ada data."
    e, x = r.equity, r.iloc[-1]
    dd = 1 - e.iloc[-1] / e.cummax().iloc[-1]
    ret = e.pct_change().dropna()
    s = (f"<b>{BOOKS[name]}</b>, hari ke-{len(r)}\n"
         f"Ekuitas ${x.equity:,.2f} dari ${e.iloc[0]:,.2f} ({e.iloc[-1] / e.iloc[0] - 1:+.2%})\n"
         f"Hari ini {ret.iloc[-1] if len(ret) else 0:+.2%}, turun dari puncak {dd:.1%}\n"
         f"Posisi: {x.longs:.0f} long, {x.shorts:.0f} short, total ${x.gross:,.0f}\n"
         f"Funding total ${r.funding.sum():+,.2f}, fee ${r.fees.sum():,.2f}, spread ${r.spread.sum():,.2f}")
    return s + (f"\n<b>STOP: penurunan melewati {MAX_DD:.0%}. Strategi ini jangan dipakai dengan uang.</b>" if dd > MAX_DD else "")


def run(capital: float, dry: bool, name: str = "carry_momentum", data=None, tgt: pd.Series | None = None) -> str:
    """One book, one day. data and tgt are given when several books share a download."""
    con = connect(name)
    now = int(time.time() * 1000)
    today = now // DAY * DAY
    if con.execute("SELECT 1 FROM runs WHERE day=?", (today,)).fetchone() and not dry:
        return "Sudah dijalankan untuk hari UTC ini; tidak ada yang diubah."
    qty = dict(con.execute("SELECT coin, qty FROM positions"))
    prev = con.execute("SELECT ts, cash FROM runs ORDER BY day DESC LIMIT 1").fetchone()
    last_ts, cash = prev or (now, capital)
    close, qv, fund, raw, live = data or fetch(today, list(qty))
    if close.iloc[-1].notna().sum() < 25:
        raise RuntimeError("yesterday's candles are missing for most coins; nothing was changed")
    gone = [s for s in qty if s not in live]                       # delisted: settle at the last close known
    tgt = target(close, qv, fund) if tgt is None else tgt.reindex(close.columns).fillna(0.0)
    tgt = tgt.where(close.iloc[-1].notna(), 0.0)
    mid = {}
    for s in set(qty) | set(tgt.index[tgt != 0]):
        mid[s] = float(live[s]["midPx"] or live[s]["markPx"]) if s in live else float(close[s].dropna().iloc[-1])
    fpay = -sum(q * mid[s] * raw[s][(raw[s].index > last_ts) & (raw[s].index <= now)].sum() for s, q in qty.items())
    cash += fpay
    eq = cash + sum(q * mid[s] for s, q in qty.items())
    fees = spread = turn = 0.0
    trades = []
    for s, usd in orders(qty, tgt, eq, mid).items():
        m = mid[s]
        if s not in gone:
            b, a = book(s)
            m = (float(b[0]["px"]) + float(a[0]["px"])) / 2
            px = fill_price(a if usd > 0 else b, abs(usd))
        else:
            px = m
        q = -qty[s] if tgt.get(s, 0.0) == 0 else usd / m
        fee = abs(q) * px * FEE
        cash -= q * px + fee
        fees, spread, turn = fees + fee, spread + abs(q) * abs(px - m), turn + abs(q) * px
        qty[s] = 0.0 if tgt.get(s, 0.0) == 0 else qty.get(s, 0.0) + q
        mid[s] = m
        trades.append((now, s, q, px, m, fee))
    qty = {s: q for s, q in qty.items() if q}
    eq = cash + sum(q * mid[s] for s, q in qty.items())
    gross = sum(abs(q) * mid[s] for s, q in qty.items())
    L, S = sum(bool(q > 0) for q in qty.values()), sum(bool(q < 0) for q in qty.values())     # plain ints: SQLite stores numpy ints as bytes
    if dry:
        return (f"DRY {name}: {len(trades)} orders, {L} long, {S} short, gross ${gross:,.2f}, net ${sum(q * mid[s] for s, q in qty.items()):+,.2f}, "
                f"turnover ${turn:,.2f}, fees ${fees:.3f}, spread ${spread:.3f}, equity ${eq:,.2f}")
    with con:                                                       # one transaction: all of the day or none of it
        con.execute("DELETE FROM positions")
        con.executemany("INSERT INTO positions VALUES(?,?)", qty.items())
        con.executemany("INSERT INTO trades VALUES(?,?,?,?,?,?)", trades)
        con.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?,?)", (today, now, eq, cash, gross, L, S, turn, fees, spread, fpay))
    return report(con, name)


def run_all(capital: float, dry: bool) -> tuple[str, bool]:
    """Every book on one download. A book that fails is reported and leaves the others alone."""
    now = int(time.time() * 1000)
    today = now // DAY * DAY
    held, todo, out, ok = set(), [], {}, True
    for b in BOOKS:
        con = connect(b)
        held |= {x for (x,) in con.execute("SELECT coin FROM positions")}
        if dry or not con.execute("SELECT 1 FROM runs WHERE day=?", (today,)).fetchone():
            todo.append(b)
        con.close()
    if not todo:
        return "Sudah dijalankan untuk hari UTC ini; tidak ada yang diubah.", True
    errors, B, mem = {}, None, None
    if "four_sleeves" in todo:
        try:
            coins = sorted(u["name"] for u in post({"type": "meta"}, 20)["universe"] if not u.get("isDelisted") and u["name"] not in NOT_CRYPTO)
            B = paper_binance.panel(coins, today, 170, DB.with_name("binance_daily.db"))
            if B["close"].index[-1] < today - 3 * DAY:
                raise RuntimeError("Binance archive is more than two days behind")
            mem = paper_books.members(B["qv"])
        except Exception as e:                                       # noqa: BLE001
            errors["four_sleeves"] = e
    extra = [] if mem is None else list(mem.columns[mem.iloc[-paper_books.SMOOTH:].any()])
    data = fetch(today, sorted(held), extra)
    close, qv, fund = data[:3]
    for b in BOOKS:
        try:
            if b in errors:
                raise errors[b]
            if b not in todo:
                out[b] = report(connect(b), b)
                continue
            if b == "four_sleeves":
                # signal of day t is traded at the open of t+2, as in the backtest: that is exactly the archive's newest day at 00:10
                last = min(B["close"].index[-1], today - 2 * DAY)
                P = {k: v.loc[:last] for k, v in B.items()}
                tgt = paper_books.four_sleeves(P["close"], P["share"], fund, mem.loc[:last])
            else:
                tgt = paper_books.regime_momentum(close, qv) if b == "regime_momentum" else None
            out[b] = run(capital, dry, b, data, tgt)
        except Exception as e:                                       # noqa: BLE001
            ok = False
            saved = not dry and connect(b).execute("SELECT 1 FROM runs WHERE day=?", (today,)).fetchone()
            out[b] = (f"<b>{BOOKS[b]}</b>: hari ini tersimpan, tetapi laporannya gagal ditampilkan ({type(e).__name__})." if saved else
                      f"<b>{BOOKS[b]}</b>: GAGAL hari ini ({type(e).__name__}). Tidak ada yang diubah.")
            print(f"{b}: {type(e).__name__}: {e}", file=sys.stderr)
    return "<b>Solvira paper trading</b> (simulasi, tanpa uang)\n\n" + "\n\n".join(out.values()), ok


def telegram(text: str) -> None:
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=10)
        except requests.RequestException:
            print("Telegram: not sent", file=sys.stderr)            # never print the exception: its URL holds the token


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true", help="compute and print, change nothing")
    p.add_argument("--status", action="store_true")
    p.add_argument("--capital", type=float, default=1000.0, help="virtual starting capital, first run only")
    a = p.parse_args()
    if a.status:
        print("\n\n".join(report(connect(b), b) for b in BOOKS))
        return 0
    print(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    try:
        msg, ok = run_all(a.capital, a.dry)
    except Exception as e:                                          # tell the operator; the day stays unrecorded and can be re-run
        telegram(f"Solvira paper portfolio GAGAL: {type(e).__name__}. Tidak ada yang diubah; jalankan ulang.")
        raise
    print(msg)
    if not a.dry:
        telegram(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
