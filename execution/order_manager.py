"""
OrderManager: handle entry, partial TP, stop loss, max-hold dengan persistent state.

Dual-strategy support (spot + derivative):
- Per-signal leverage (1x spot, up to 5x deriv)
- TP levels format: (pct, sell_fraction_of_remaining, post_action)
  post_action: None | "breakeven"
- SL mode: "pct" (fixed % cutloss) atau "swing_low"/"swing_high" (absolute price)
- Direction-aware (long/short) — entry_long market_buy, entry_short market_sell
- Slippage guard per-signal (compare actual fill vs signal price)
- Per-strategy open position count untuk per-pool capacity tracking
- Structure break check untuk deriv: re-detect swing, jika jebol → close
"""
import os
import time
import json
import uuid
import concurrent.futures
import pandas as pd
import requests
from dataclasses import dataclass, asdict, fields, field
from typing import Optional
from loguru import logger
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from eth_account import Account
from hyperliquid.utils.types import Cloid

from config import (
    HYPERLIQUID_PRIVATE_KEY, HYPERLIQUID_ACCOUNT, get_api_url,
    TAKE_PROFITS, CUTLOSS_PCT, USE_BREAKEVEN_AFTER_TP1, MAX_HOLD_HOURS,
    MAX_OPEN_POSITIONS, MIN_POSITION_SIZE_USD, MAX_POSITION_SIZE_USD,
    LEVERAGE, USE_ISOLATED_MARGIN, SLIPPAGE_TOLERANCE, DRY_RUN, DATA_DIR,
    COOLDOWN_AFTER_CLOSE_MINUTES,
    INITIAL_CAPITAL_USD,
    SPOT, DERIVATIVE,
    PSAR_STEP, PSAR_MAX_STEP, PSAR_HOLD_MAX_HOURS,
    TAKER_FEE_RATE,
)
from strategy.base_strategy import TradeSignal
from monitoring import costs as _costs
from monitoring import fills as _fills


# --- Decision-price / book logging (observability ONLY) -----------------------
# The l2Book snapshot only splits spread from slippage; it is never read by an
# entry, exit, sizing or order decision. Hard total cap so a slow or failed
# fetch can never delay an order by more than this.
BOOK_SNAPSHOT_TIMEOUT_SEC = 0.25
# Close reasons that are stops: NO book snapshot at all, so neither the stop,
# its retries, nor the rest of the management loop ever waits on it. Their
# cost is measured against the decision price (all_mids) only.
STOP_CLOSE_REASONS = frozenset({"sl", "be_stop", "structure_break"})
_book_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                   thread_name_prefix="book")

# --- Exit / entry journal ------------------------------------------------------
# Fills are read from this long before an order was sent, so an exchange clock a
# little behind ours never hides a fill. The 60-minute per-asset cooldown keeps
# the previous position's fills out of the window.
FILLS_LOOKBACK_MS = 60_000
# Size gone from the exchange with no fill to explain it: wait this long for the
# fill history to catch up before keeping it as an unresolved record.
UNSETTLED_GRACE_MS = 120_000
# A position without a hard stop gets a placement attempt at most this often.
SL_RETRY_INTERVAL_SEC = 300
# How far back an orphan's opening fill is searched for its entry time.
ORPHAN_FILL_LOOKBACK_MS = 7 * 24 * 3600 * 1000
STATE_SCHEMA = 2


def _new_cloid() -> str:
    return "0x" + uuid.uuid4().hex


# Every stop the bot places carries a cloid with this prefix, so a resting
# trigger can be proven to be the bot's: only those are ever adopted as a
# position's stop or cancelled. The owner's own orders are never touched.
BOT_STOP_CLOID_PREFIX = "0x534c0000"


def _new_stop_cloid() -> str:
    return BOT_STOP_CLOID_PREFIX + uuid.uuid4().hex[:24]


def _is_bot_stop(order: dict) -> bool:
    return str(order.get("cloid") or "").lower().startswith(BOT_STOP_CLOID_PREFIX)


def _parse_order_response(result) -> tuple:
    """Classify an SDK order answer.

    ("filled", [(size, price, oid), ...])  something filled; sizes are what filled
    ("rejected", detail)  nothing filled, for certain: top-level error, status
                          "ok" with an in-band {"error": ...}, or None (the SDK
                          sent nothing because the coin has no open position)
    ("unknown", detail)   cannot tell from the answer; ask the exchange
    """
    if result is None:
        return "rejected", "no order sent (no open position on the exchange)"
    if not isinstance(result, dict):
        return "unknown", repr(result)
    if result.get("status") != "ok":
        return "rejected", str(result)
    try:
        statuses = result["response"]["data"]["statuses"]
    except (KeyError, TypeError):
        return "unknown", str(result)
    filled, errors = [], []
    for s in statuses or []:
        if not isinstance(s, dict):
            continue
        f = s.get("filled")
        if f:
            try:
                sz, px = float(f["totalSz"]), float(f["avgPx"])
            except (KeyError, TypeError, ValueError):
                return "unknown", str(result)
            if sz > 0:
                filled.append((sz, px, f.get("oid")))
        elif "error" in s:
            errors.append(str(s["error"]))
    if filled:
        return "filled", filled
    if errors:
        return "rejected", "; ".join(errors)
    return "unknown", str(result)


def _atomic_write(path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _sl_price(sl_mode, suggested_sl_price, strategy_type, is_long, actual_price) -> float:
    if sl_mode in ("swing_low", "swing_high") and suggested_sl_price:
        return suggested_sl_price
    cutloss = SPOT["cutloss_pct"] if strategy_type == "spot" else CUTLOSS_PCT
    if is_long:
        return actual_price * (1 + cutloss / 100)
    return actual_price * (1 - cutloss / 100)


def _fetch_l2_top(base_url: str, coin: str, timeout: float) -> dict:
    """One l2Book POST → {bid, ask, mid, time_ms}. Raises on any problem."""
    r = requests.post(f"{base_url}/info", json={"type": "l2Book", "coin": coin},
                      timeout=(timeout, timeout))
    r.raise_for_status()
    data = r.json()
    bids, asks = data["levels"][0], data["levels"][1]
    bid, ask = float(bids[0]["px"]), float(asks[0]["px"])
    return {"bid": bid, "ask": ask, "mid": (bid + ask) / 2,
            "time_ms": int(data.get("time") or time.time() * 1000)}


def _normalize_tp_levels(levels) -> list[tuple]:
    """Normalisasi format TP: support (pct, frac) atau (pct, frac, post_action)."""
    normalized = []
    for lvl in levels:
        if len(lvl) == 2:
            normalized.append((float(lvl[0]), float(lvl[1]), None))
        else:
            normalized.append((float(lvl[0]), float(lvl[1]),
                               lvl[2] if len(lvl) > 2 else None))
    return normalized


@dataclass
class Position:
    asset: str
    entry_price: float
    entry_size_coin: float
    entry_size_usd: float
    entry_time_ms: int
    tp_levels_remaining: list
    tp_hit_count: int = 0
    initial_sl_price: float = 0.0
    current_sl_price: float = 0.0
    sl_oid: Optional[int] = None
    remaining_size_coin: Optional[float] = None   # None → entry_size_coin
    last_signal_time: Optional[str] = None
    # Dual-strategy fields (default ke spot long supaya backward-compat dengan state lama)
    strategy_type: str = "spot"
    leverage: int = 1
    is_long: bool = True
    entry_swing_price: Optional[float] = None     # swing low (long) atau high (short)
    sl_mode: str = "pct"                          # "pct" | "swing_low" | "swing_high"
    risk_usd: Optional[float] = None              # audit field untuk risk-based sizing
    # Observability (informational only — NO trading decision may read these)
    indicators_snapshot: Optional[dict] = None    # indicator values captured at entry
    max_favorable_pct: float = 0.0                # MFE: best direction-% seen while open
    max_adverse_pct: float = 0.0                  # MAE: worst direction-% seen while open
    fees_partial_usd: float = 0.0                 # accumulated partial-close fee estimates
    entry_cost: Optional[dict] = None             # v4 entry decision/book/fill columns (logging only)
    # Exit journal (see OrderManager._settle). Exits are keyed position_id:x<seq>.
    position_id: str = ""
    exit_seq: int = 0
    pending_exit: Optional[dict] = None           # write-ahead intent of an order in flight
    fills_since_ms: int = 0                       # this position's fills start here
    entry_oid: Optional[int] = None
    origin: str = "bot"                           # "bot" | "intent" (recovered) | "orphan"
    seen_tids: list = field(default_factory=list)     # fills already in a record
    seen_oids: list = field(default_factory=list)     # orders already in a record
    unsettled_since_ms: Optional[int] = None
    last_record_key: Optional[str] = None
    last_record_pnl: Optional[float] = None
    be_stop_pending: bool = False
    unresolved_key: Optional[str] = None          # an exit recorded with no fill yet
    unresolved_until_ms: Optional[int] = None     # its fill, when it shows, is older
    unresolved_size: Optional[float] = None       # and adds up to at most this size
    unresolved_reason: Optional[str] = None
    unresolved_cloid: Optional[str] = None        # the unresolved exit's own order, when known
    unresolved_oids: list = field(default_factory=list)
    past_sl_oids: list = field(default_factory=list)  # earlier stops: their fills are stop exits

    def __post_init__(self):
        if self.remaining_size_coin is None:
            self.remaining_size_coin = self.entry_size_coin
        if not self.position_id:
            self.position_id = f"{self.asset}-{int(self.entry_time_ms)}"
        if not self.fills_since_ms:
            self.fills_since_ms = int(self.entry_time_ms) - FILLS_LOOKBACK_MS

    @classmethod
    def from_dict(cls, data: dict) -> "Position":
        valid = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)

    def to_dict(self):
        return asdict(self)


class OrderManager:
    STATE_FILE = DATA_DIR / "positions_state.json"
    # Bug C fix: a full close must be CONFIRMED flat on the exchange before we
    # record it closed. On an unconfirmed close, retry up to this many attempts
    # total (with a short settle pause between) before keeping the position in
    # state + alerting — never write a phantom "closed" row.
    CLOSE_MAX_ATTEMPTS = 3
    CLOSE_RETRY_SLEEP_SEC = 1.5
    def __init__(self, info=None, exchange=None):
        self.info = info or Info(get_api_url(), skip_ws=True)
        if exchange is None:
            wallet = Account.from_key(HYPERLIQUID_PRIVATE_KEY)
            exchange = Exchange(
                wallet,
                base_url=get_api_url(),
                account_address=HYPERLIQUID_ACCOUNT,
            )
        self.exchange = exchange
        self.positions: dict[str, Position] = self._load_state()
        self._szDecimals_cache: dict[str, int] = {}
        self._cooldown_until: dict[str, float] = {}

        self._reconcile_with_exchange()
        self._flush_outbox()

    # ------------------------------------------------------------ durable state

    @property
    def journal(self) -> dict:
        """Bookkeeping saved in the same file and the same write as the positions:
          outbox           exit records not yet taken by every sink (DB, tax, health)
          pending_entries  entry intents, saved BEFORE market_open is sent
          stale_stops      stops of closed positions (or replaced stops) still to
                           be cancelled; retried until the exchange confirms
          provisional      exits recorded at full size from an order answer whose
                           fills were not all visible yet; completed (real fee)
                           when they are
          unresolved       finished positions whose closing exit is unresolved;
                           resolved here when its fills appear
        """
        j = self.__dict__.get("_journal")
        if j is None:
            j = self.__dict__["_journal"] = self._empty_journal()
        return j

    @staticmethod
    def _empty_journal() -> dict:
        return {"outbox": [], "pending_entries": {}, "stale_stops": [], "provisional": [],
                "unresolved": []}

    def _backup_file(self):
        return self.STATE_FILE.with_name(self.STATE_FILE.name + ".bak")

    @staticmethod
    def _alert(msg: str, kind: str):
        try:
            from notifications.telegram import notify_critical_error
            notify_critical_error(msg, kind)
        except Exception as e:
            logger.warning(f"Alert '{kind}' could not be sent: {e}")

    def _alert_throttled(self, key: str, msg: str, kind: str, every_sec: float = 3600):
        last = self.__dict__.setdefault("_alerted_at", {})
        now = time.time()
        if now - last.get(key, 0) >= every_sec:
            last[key] = now
            self._alert(msg, kind)

    def _load_state(self) -> dict[str, Position]:
        """Positions and journal from disk. A file that cannot be parsed is moved
        aside (never overwritten) and the backup copy, written with every save,
        is used instead."""
        for path in (self.STATE_FILE, self._backup_file()):
            if not path.exists():
                continue
            try:
                positions, journal = self._parse_state(
                    json.loads(path.read_text(encoding="utf-8")))
            except Exception as e:
                kept = path.with_name(f"{path.name}.corrupt-{int(time.time() * 1000)}")
                try:
                    os.replace(path, kept)
                except OSError:
                    kept = path
                logger.error(f"State file {path.name} unreadable ({e}); preserved as {kept.name}")
                self._alert(f"State file {path.name} unreadable ({e}); preserved as "
                            f"{kept.name}. Trying the backup copy.", "state_corrupt")
                continue
            if path != self.STATE_FILE:
                logger.warning(f"Positions restored from backup {path.name}")
                self._alert(f"Positions restored from backup {path.name}", "state_restored")
            self.__dict__["_journal"] = journal
            return positions
        return {}

    def _parse_state(self, data) -> tuple:
        if not isinstance(data, dict):
            raise ValueError("state is not a JSON object")
        if data.get("__schema__") == STATE_SCHEMA:
            raw = data.get("positions") or {}
            journal = {"outbox": list(data.get("outbox") or []),
                       "pending_entries": dict(data.get("pending_entries") or {}),
                       "stale_stops": list(data.get("stale_stops") or []),
                       "provisional": list(data.get("provisional") or []),
                       "unresolved": list(data.get("unresolved") or [])}
        else:  # legacy file: a plain {asset: position} map
            raw, journal = data, self._empty_journal()
        positions = {}
        for asset, pos_dict in raw.items():
            try:
                positions[asset] = Position.from_dict(pos_dict)
            except TypeError as e:
                logger.error(f"Cannot reconstruct {asset} position: {e}. Dropping.")
                self._alert(f"State: cannot reconstruct {asset} ({e}); dropped, the next "
                            f"sync adopts it from the exchange", "state_corrupt")
        return positions, journal

    def _save_state(self):
        """Atomic, fsynced write of positions + journal, then the same bytes to
        the backup copy. A crash leaves at least one complete copy."""
        data = {"__schema__": STATE_SCHEMA,
                "positions": {asset: pos.to_dict() for asset, pos in self.positions.items()},
                "outbox": self.journal["outbox"],
                "pending_entries": self.journal["pending_entries"],
                "stale_stops": self.journal["stale_stops"],
                "provisional": self.journal["provisional"],
                "unresolved": self.journal["unresolved"]}
        text = json.dumps(data, indent=2, default=str)
        _atomic_write(self.STATE_FILE, text)
        _atomic_write(self._backup_file(), text)

    def _live_sl_orders(self, closing_side: Optional[dict] = None,
                        tracked: Optional[dict] = None) -> Optional[dict[str, int]]:
        """Map asset → oid of a LIVE resting reduce-only trigger (stop-loss) order
        on the exchange, queried via frontend_open_orders (the basic open_orders
        endpoint does NOT carry reduceOnly/isTrigger, so it can't identify an SL).

        Reconcile uses this to ADOPT an already-live hard SL instead of blanking +
        re-placing it (which left a window with no hard SL). The bot only ever
        rests a single reduce-only trigger (the SL) per position, so a reduce-only
        trigger order on an asset IS that asset's live SL.

        Returns:
          dict{asset: oid}  on a successful query (possibly empty → no live SLs).
          None              if no info client or the query failed — the caller then
                            SKIPS the SL sync this cycle (keeps existing sl_oid +
                            the soft SL) rather than risk a duplicate placement.
        """
        info = getattr(self, "info", None)
        if info is None:
            return None
        try:
            orders = info.frontend_open_orders(HYPERLIQUID_ACCOUNT)
        except Exception as e:
            logger.warning(f"frontend_open_orders query failed during reconcile: {e}")
            return None
        live: dict[str, int] = {}
        stale = self._stale_oids()
        try:
            for o in orders or []:
                if not o.get("reduceOnly"):
                    continue
                if not o.get("isTrigger"):
                    continue
                coin, oid = o.get("coin"), o.get("oid")
                if coin is None or oid is None:
                    continue
                if (tracked or {}).get(coin) == int(oid):
                    live[coin] = int(oid)   # the stop the position already holds
                    continue
                if int(oid) in stale or not _is_bot_stop(o):
                    continue            # a retired stop, or one the bot did not place
                want = (closing_side or {}).get(coin)
                if want and o.get("side") and o.get("side") != want:
                    continue            # would not close this position: not its stop
                # One SL per position — keep the first live trigger seen per asset.
                live.setdefault(coin, int(oid))
        except (TypeError, ValueError, AttributeError) as e:
            logger.warning(f"Could not parse open orders during reconcile: {e}")
            return None
        return live
    def _live_trigger_oids(self) -> Optional[set]:
        """Oids of every resting reduce-only trigger order, or None if unreadable."""
        try:
            orders = self.info.frontend_open_orders(HYPERLIQUID_ACCOUNT)
            stale = self._stale_oids()
            return {int(o["oid"]) for o in orders or []
                    if o.get("reduceOnly") and o.get("isTrigger") and o.get("oid") is not None
                    and int(o["oid"]) not in stale}
        except Exception as e:
            logger.warning(f"Open orders unreadable; stop check skipped this cycle: {e}")
            return None

    def _reconcile_with_exchange(self, periodic: bool = False):
        """Two-way reconciliation between local state and the exchange.

        Runs at startup (periodic=False) and as a periodic safety net (Bug D,
        periodic=True). The per-cycle sync_with_exchange does the same position
        work every minute; this adds the full stop-loss check:
          * a larger size on the exchange is taken over,
          * entry intents left by a crash or a lost response are resolved,
          * exits the bot did not record (smaller or gone on the exchange) are
            written from the exchange fills; with no matching fill the exit is
            kept as an unresolved record and alerted, never given a made-up price,
          * orphan adoption: a position on the exchange but absent from state,
          * SL check-before-replace: adopt a live reduce-only trigger's oid, place
            a fresh SL ONLY when none is live (no blank-then-replace gap).
        """
        if DRY_RUN:
            return
        tag = "PERIODIC RECONCILE" if periodic else "STARTUP RECONCILE"
        try:
            user_state = self.info.user_state(HYPERLIQUID_ACCOUNT)
            exch = self._exchange_positions(user_state)

            for asset, local_pos in list(self.positions.items()):
                p = exch.get(asset)
                if p is None:
                    continue
                exchange_size = abs(float(p["szi"]))
                if exchange_size - local_pos.remaining_size_coin > 0.01 * local_pos.entry_size_coin:
                    logger.warning(
                        f"{tag}: SIZE MISMATCH {asset}: local={local_pos.remaining_size_coin:.4f}, "
                        f"exchange={exchange_size:.4f}. Updating local."
                    )
                    local_pos.remaining_size_coin = exchange_size

            for asset, intent in list(self.journal["pending_entries"].items()):
                self._isolated(asset, self._resolve_pending_entry, intent, exch.get(asset))
            # At startup no grace: what left the exchange while the bot was down
            # has had time to reach the fill history.
            grace = UNSETTLED_GRACE_MS if periodic else 0
            for asset, pos in list(self.positions.items()):
                self._isolated(asset, self._sync_position, pos, exch.get(asset), grace)

            imported_assets = [a for a, p in exch.items()
                               if a not in self.positions and not self._intent_owns(a, p)
                               and self._adopt_orphan(a, p, tag)]
            if imported_assets:
                self._alert(f"{tag}: adopted {len(imported_assets)} exchange orphan "
                            f"position(s) into state: {imported_assets}", "reconcile_orphan")

            self._cancel_stale_stops()
            self._complete_provisional()
            self._resolve_finished_unresolved()
            self._sync_stop_losses(list(self.positions), tag)
            self._sweep_bot_stops()
            self._save_state()
            self._flush_outbox()

        except Exception as e:
            logger.exception(
                f"{tag} failed: {e} — proceeding with local state (RISKY)"
            )
            self._alert(f"{tag} failed: {e} — proceeding with local state (RISKY)",
                        "reconcile_failed")

    def _sync_stop_losses(self, assets: list, tag: str = "SL SYNC"):
        """SL check-before-replace (Bug D core) for `assets`.

        Adopt a live reduce-only SL's oid if one already rests; place a fresh SL
        ONLY when none is live. Never blank-then-replace, so there is no gap with
        no hard SL. On an open-orders query failure (None) skip the sync: keep the
        existing sl_oid + the soft SL and retry later, rather than risk placing a
        duplicate SL on top of a live one."""
        live_sl = self._live_sl_orders(
            {a: ("A" if p.is_long else "B") for a, p in self.positions.items()},
            {a: p.sl_oid for a, p in self.positions.items() if p.sl_oid is not None})
        if live_sl is None:
            logger.warning(
                f"{tag}: open-orders query unavailable — skipping SL sync this "
                f"cycle (existing hard SL + soft SL retained, retry next cycle)."
            )
            return
        for asset in assets:
            pos = self.positions.get(asset)
            if pos is None or pos.remaining_size_coin <= 0 or pos.current_sl_price <= 0:
                continue
            if asset in live_sl:
                if pos.sl_oid != live_sl[asset]:
                    logger.info(
                        f"{tag}: {asset} already has a live SL "
                        f"(oid={live_sl[asset]}) — adopting, no re-place."
                    )
                pos.sl_oid = live_sl[asset]
            else:
                logger.info(
                    f"{tag}: no live SL for {asset} — placing one "
                    f"@ ${pos.current_sl_price:.4f}."
                )
                size = self._stop_size(pos)
                if size <= self._dust(asset):
                    continue        # flat on the exchange, awaiting its fills: no stop
                pos.sl_oid = self._place_stop_loss(asset, size, pos.current_sl_price, pos.is_long)
        self._save_state()

    @staticmethod
    def _exchange_positions(user_state) -> dict:
        """coin → raw position dict for every non-zero position. Raises on a
        malformed answer, so callers treat it as unreadable."""
        out = {}
        for p in user_state["assetPositions"]:
            pos = p["position"]
            if float(pos["szi"]) != 0:
                out[pos["coin"]] = pos
        return out

    def _isolated(self, asset: str, fn, *args):
        """Run one asset's step; an error is logged and alerted and never stops
        the other assets."""
        try:
            return fn(*args)
        except Exception as e:
            logger.exception(f"{fn.__name__} failed for {asset}: {e} — other assets continue")
            self._alert_throttled(f"{fn.__name__}:{asset}",
                                  f"{fn.__name__} failed for {asset}: {e}", "position_error")
            return None

    # ------------------------------------------------------------------ helpers
    def open_position_count(self) -> int:
        return len(self.positions)
    def open_position_count_by_strategy(self) -> dict[str, int]:
        counts = {"spot": 0, "derivative": 0}
        for pos in self.positions.values():
            counts[pos.strategy_type] = counts.get(pos.strategy_type, 0) + 1
        return counts
    def setup_leverage_for_asset(self, asset: str, leverage: int):
        try:
            self.exchange.update_leverage(leverage, asset, is_cross=not USE_ISOLATED_MARGIN)
            logger.info(f"Leverage set: {asset} @ {leverage}x isolated")
        except Exception as e:
            logger.warning(f"Failed to set leverage for {asset}: {e}")
    def _sz_decimals(self, asset: str) -> int:
        """szDecimals for an asset, cached (one meta() round-trip per asset).

        Shared by _round_size and _round_price so the lookup/cache logic lives in
        exactly one place.
        """
        if asset not in self._szDecimals_cache:
            meta = self.info.meta()
            for asset_info in meta["universe"]:
                if asset_info["name"] == asset:
                    self._szDecimals_cache[asset] = asset_info.get("szDecimals", 4)
                    break
            else:
                self._szDecimals_cache[asset] = 4
        return self._szDecimals_cache[asset]
    def _round_size(self, asset: str, size: float) -> float:
        return round(size, self._sz_decimals(asset))
    def _round_price(self, asset: str, price: float) -> float:
        """Round a price to Hyperliquid's wire-precision rule before sending an order.

        Hyperliquid rejects any order price with more than 5 significant figures, OR
        more than (MAX_DECIMALS - szDecimals) decimal places, where MAX_DECIMALS is 6
        for perps and 8 for spot (integer prices are always allowed). The SDK applies
        this for market_open via _slippage_price, but exchange.order (our manual SL
        path) does NOT — so an unrounded SL trigger such as 1663.452 / 67.54062 was
        rejected IN-BAND by the exchange and the SL silently never landed. Mirror the
        SDK rule here so every price we submit is wire-valid.

        These positions are perp-1x (labeled "spot"), so use the PERP cap of
        (6 - szDecimals) decimals. If genuine spot markets are ever added, those
        assets need 8 instead of 6.

        Worked examples (perp):
            1663.452 (ETH, szDecimals=4) → "{:.5g}"→1663.5, round(·, 6-4=2) → 1663.5
            67.54062 (SOL, szDecimals=2) → "{:.5g}"→67.541, round(·, 6-2=4) → 67.541
            63700.0  (already valid)                                        → 63700.0
        """
        price = float(price)
        try:
            return round(float(f"{price:.5g}"), 6 - self._sz_decimals(asset))
        except Exception as e:
            logger.warning(
                f"_round_price: szDecimals lookup failed for {asset} ({e}); "
                f"falling back to 5 sig figs / 6 decimals"
            )
            return round(float(f"{price:.5g}"), 6)
    def _round_price_aggressive(self, asset: str, price: float) -> float:
        """A rounder price for a precision-rejection retry: 4 significant figures and
        one fewer decimal place than the standard rule, to clear a tick edge case
        where the precisely-rounded value is still rejected. Only used on a retry —
        never as the first attempt."""
        price = float(price)
        try:
            decimals = max(0, (6 - self._sz_decimals(asset)) - 1)
        except Exception:
            decimals = 5
        return round(float(f"{price:.4g}"), decimals)
    def _close_side(self, pos: Position) -> str:
        return "short_close" if not pos.is_long else "long_close"

    def _partial_close_side(self, pos: Position) -> str:
        return "short_partial_close" if not pos.is_long else "long_partial_close"

    def _compute_pnl_usd(self, pos: Position, exit_price: float, size_coin: float) -> float:
        if pos.is_long:
            return (exit_price - pos.entry_price) * size_coin
        return (pos.entry_price - exit_price) * size_coin
    def _compute_pnl_pct(self, pos: Position, exit_price: float) -> float:
        if pos.entry_price <= 0:
            return 0.0
        raw = (exit_price / pos.entry_price - 1) * 100
        return raw if pos.is_long else -raw
    def _direction_pct_change(self, pos: Position, current_price: float) -> float:
        """% gain dari arah posisi: long positif jika harga naik, short positif jika harga turun."""
        if pos.entry_price <= 0:
            return 0.0
        raw = (current_price - pos.entry_price) / pos.entry_price * 100
        return raw if pos.is_long else -raw
    def _sl_triggered(self, pos: Position, current_price: float) -> bool:
        if pos.is_long:
            return current_price <= pos.current_sl_price
        return current_price >= pos.current_sl_price
    def _resolve_sl_price(self, signal: TradeSignal, actual_price: float) -> float:
        """Hitung SL price berdasarkan sl_mode signal."""
        return _sl_price(signal.sl_mode, signal.suggested_sl_price, signal.strategy_type,
                         signal.is_long, actual_price)

    def _resolve_tp_levels(self, signal: TradeSignal) -> list[tuple]:
        if signal.strategy_type == "spot":
            return _normalize_tp_levels(SPOT["take_profits"])
        if signal.strategy_type == "derivative":
            return _normalize_tp_levels(DERIVATIVE["take_profits"])
        return _normalize_tp_levels(TAKE_PROFITS)
    def _max_hold_hours(self, pos: Position) -> float:
        if pos.strategy_type == "spot":
            return SPOT["max_hold_hours"]
        if pos.strategy_type == "derivative":
            return DERIVATIVE["max_hold_hours"]
        return MAX_HOLD_HOURS
    def _fetch_candles_for_psar(self, asset):
        try:
            now = int(time.time() * 1000)
            start = now - 100 * 300_000  # 100 x 5m
            candles = self.info.candles_snapshot(asset, "5m", start, now)
            if not candles or len(candles) < 10:
                return None
            return pd.DataFrame([
                {"high": float(c["h"]), "low": float(c["l"]), "close": float(c["c"])}
                for c in candles
            ])
        except Exception as e:
            logger.warning(f"PSAR candle fetch failed {asset}: {e}")
            return None
    def _psar_favors_hold(self, pos) -> bool:
        """True if PSAR still favors the trade direction (long: SAR<price, short: SAR>price).
        Conservative: if candles unavailable, return False (i.e. allow close)."""
        df = self._fetch_candles_for_psar(pos.asset)
        if df is None or len(df) < 10:
            return False
        from strategy.indicators import compute_psar
        try:
            sar = compute_psar(df, step=PSAR_STEP, max_step=PSAR_MAX_STEP)
            price = float(df["close"].iloc[-2])   # closed candle
            sar_val = float(sar.iloc[-2])
        except Exception as e:
            logger.warning(f"PSAR compute failed {pos.asset}: {e}")
            return False
        return sar_val < price if pos.is_long else sar_val > price

    # ------------------------------------------------------------------ entry
    def _snapshot_book(self, asset: str, timing: str) -> Optional[dict]:
        """Top of book for cost logging. Never raises; returns None on any
        failure (warning logged) and never waits longer than
        BOOK_SNAPSHOT_TIMEOUT_SEC. Logs how long each fetch took."""
        t0 = time.perf_counter()
        try:
            info = getattr(self, "info", None)
            base_url = getattr(info, "base_url", None)
            if not isinstance(base_url, str) or not base_url.startswith("http"):
                return None  # no live info client (unit-test harness)
            n2c = getattr(info, "name_to_coin", None)
            coin = n2c.get(asset, asset) if isinstance(n2c, dict) else asset
            fut = _book_pool.submit(_fetch_l2_top, base_url, coin, BOOK_SNAPSHOT_TIMEOUT_SEC)
            book = fut.result(timeout=BOOK_SNAPSHOT_TIMEOUT_SEC)
            fetch_ms = (time.perf_counter() - t0) * 1000
            book.update(fetch_ms=round(fetch_ms, 1), timing=timing)
            logger.info(f"BOOK {asset} {timing}: bid={book['bid']} ask={book['ask']} "
                        f"fetch_ms={fetch_ms:.0f}")
            return book
        except Exception as e:
            fetch_ms = (time.perf_counter() - t0) * 1000
            logger.warning(f"BOOK {asset} {timing}: snapshot failed after "
                           f"{fetch_ms:.0f}ms ({type(e).__name__}: {e}) — "
                           f"book cost columns left empty")
            return None
    @staticmethod
    def _safe_cost(builder, *args) -> dict:
        """Build a cost dict; any error → {} (logging must never block trading)."""
        try:
            return builder(*args)
        except Exception as e:
            logger.warning(f"Cost logging build failed: {e}")
            return {}
    def execute_entry(self, signal: TradeSignal, size_usd: float) -> bool:
        """Execute market open + place stop loss order.

        Live path order (defect E): the entry intent (strategy, leverage, TP/SL
        parameters, client order id) is saved BEFORE the order is sent. A crash,
        timeout or lost response is then resolved from the exchange with the
        real metadata, never by guessing."""
        # Cost logging only: decision wall clock from the strategy; fall back to
        # now (start of execute_entry) for signals built without it.
        decided_ms = getattr(signal, "decided_at_ms", None) or int(time.time() * 1000)
        candle_close_ms = getattr(signal, "price_candle_close_ms", None)
        if size_usd < MIN_POSITION_SIZE_USD:
            logger.warning(f"Skip {signal.asset}: size ${size_usd:.2f} < min")
            return False
        if size_usd > MAX_POSITION_SIZE_USD:
            logger.error(f"REJECTED {signal.asset}: size > MAX")
            return False
        if signal.asset in self.positions or signal.asset in self.journal["pending_entries"]:
            return False
        if any(s["asset"] == signal.asset for s in self.journal["stale_stops"]) \
                and not self._cancel_stale_stops(signal.asset):
            # A closed position's stop still rests: a new position here could be
            # closed by it. Enter only once the exchange confirms it is gone.
            logger.warning(f"Entry {signal.asset} skipped: an old stop is not cancelled yet")
            return False
        if len(self.positions) >= MAX_OPEN_POSITIONS:
            return False

        cooldown_ts = self.__dict__.setdefault("_cooldown_until", {}).get(signal.asset, 0)
        if time.time() < cooldown_ts:
            remaining_min = (cooldown_ts - time.time()) / 60
            logger.debug(f"{signal.asset} in cooldown ({remaining_min:.1f}m remaining), skip")
            return False

        leverage = signal.leverage or 1
        self.setup_leverage_for_asset(signal.asset, leverage)

        # Notional = margin × leverage. size_usd di sini adalah margin.
        notional_usd = size_usd * leverage
        size_coin = self._round_size(signal.asset, notional_usd / signal.price)

        if DRY_RUN:
            logger.info(
                f"[DRY_RUN] Would {'BUY' if signal.is_long else 'SELL'} "
                f"{signal.asset}: {size_coin} @ ~{signal.price} ({signal.strategy_type}, {leverage}x)"
            )
            tp_levels = self._resolve_tp_levels(signal)
            sl_price = self._resolve_sl_price(signal, signal.price)
            self.positions[signal.asset] = Position(
                asset=signal.asset,
                entry_price=signal.price,
                entry_size_coin=size_coin,
                remaining_size_coin=size_coin,
                entry_size_usd=size_coin * signal.price,
                entry_time_ms=int(time.time() * 1000),
                tp_levels_remaining=tp_levels,
                initial_sl_price=sl_price,
                current_sl_price=sl_price,
                strategy_type=signal.strategy_type,
                leverage=leverage,
                is_long=signal.is_long,
                entry_swing_price=signal.suggested_sl_price if signal.sl_mode in ("swing_low", "swing_high") else None,
                sl_mode=signal.sl_mode,
                risk_usd=size_usd,
                indicators_snapshot=signal.indicators_snapshot,
                entry_cost=self._safe_cost(
                    _costs.entry_cost, signal.is_long, signal.price,
                    decided_ms, int(time.time() * 1000), None, None, candle_close_ms),
            )
            self._save_state()
            return True

        cloid = _new_cloid()
        intent = {
            "asset": signal.asset, "is_long": signal.is_long, "size_coin": size_coin,
            "leverage": leverage, "strategy_type": signal.strategy_type,
            "sl_mode": signal.sl_mode, "suggested_sl_price": signal.suggested_sl_price,
            "tp_levels": self._resolve_tp_levels(signal), "risk_usd": size_usd,
            "indicators_snapshot": signal.indicators_snapshot,
            "signal_price": signal.price, "decided_ms": decided_ms,
            "candle_close_ms": candle_close_ms, "cloid": cloid,
            "sent_ms": int(time.time() * 1000),
        }
        self.journal["pending_entries"][signal.asset] = intent
        try:
            self._save_state()
        except Exception as e:
            self.journal["pending_entries"].pop(signal.asset, None)
            logger.exception(f"Entry {signal.asset} aborted: intent not saved ({e})")
            return False

        try:
            book = self._snapshot_book(signal.asset, _costs.BOOK_BEFORE_SEND)
            send_ms = int(time.time() * 1000)
            try:
                result = self.exchange.market_open(
                    signal.asset, signal.is_long, size_coin, None, SLIPPAGE_TOLERANCE,
                    cloid=Cloid.from_str(cloid),
                )
            except Exception as e:
                logger.exception(f"Entry {signal.asset}: outcome unknown ({e}) — "
                                 f"checking the exchange before anything else")
                return self._resolve_entry_now(signal.asset)

            outcome, detail = _parse_order_response(result)
            if outcome == "rejected":
                logger.error(f"Entry failed: {result}")
                self._drop_entry_intent(signal.asset)
                return False
            if outcome == "unknown":
                logger.error(f"No fill in response: {result}")
                return self._resolve_entry_now(signal.asset)

            actual_size = sum(sz for sz, _, _ in detail)
            actual_price = _costs.vwap([(sz, px) for sz, px, _ in detail])
            position = self._position_from_intent(
                intent, actual_price, actual_size, int(time.time() * 1000),
                entry_oid=detail[0][2], origin="bot",
                entry_cost=self._safe_cost(
                    _costs.entry_cost, signal.is_long, signal.price,
                    decided_ms, send_ms, book, actual_price, candle_close_ms))
            # Ours from here on: in state before anything else can fail.
            self.positions[signal.asset] = position
            self.journal["pending_entries"].pop(signal.asset, None)
            self._save_state()

            # Slippage guard per-strategy (spot 0.3%)
            slippage_threshold_pct = SPOT["max_entry_slippage_pct"] \
                if signal.strategy_type == "spot" else 1.0  # 1% default untuk deriv
            slippage_pct = abs(actual_price - signal.price) / signal.price * 100
            if slippage_pct > slippage_threshold_pct:
                logger.warning(
                    f"SLIPPAGE GUARD {signal.asset}: actual fill ${actual_price:.6f} "
                    f"vs signal ${signal.price:.6f} → {slippage_pct:.2f}% > {slippage_threshold_pct}% threshold. "
                    f"Closing immediately to avoid bad entry."
                )
                # Same verify-fill close as every full close (Bug C), and the
                # round trip is recorded like any other exit. If it cannot be
                # confirmed flat the position stays managed with a hard SL.
                if not self._close_full_position(signal.asset, "slippage_rollback", actual_price):
                    logger.error(
                        f"Slippage-rollback close NOT confirmed for {signal.asset} — "
                        f"kept in state and protected"
                    )
                    self._sync_stop_losses([signal.asset], "SLIPPAGE ROLLBACK")
                return False

            sl_oid = self._place_stop_loss(signal.asset, actual_size, position.current_sl_price,
                                           signal.is_long)
            position.sl_oid = sl_oid  # real oid on success, None on failure
            # On failure _place_stop_loss has already logged the exact exchange
            # rejection reason and fired the Telegram alert (centralized). The entry
            # is NOT rolled back — the soft SL protects it and sync_with_exchange
            # retries the hard SL.
            self._save_state()

            side_label = "LONG" if signal.is_long else "SHORT"
            logger.info(
                f"✅ ENTERED {side_label} {signal.asset} ({signal.strategy_type} {leverage}x): "
                f"{actual_size} @ ${actual_price:.4f} SL=${position.current_sl_price:.4f}"
            )
            return True

        except Exception as e:
            logger.exception(f"Entry exception for {signal.asset}: {e}")
            return signal.asset in self.positions

    def _position_from_intent(self, intent: dict, entry_price: float, size: float,
                              entry_time_ms: int, entry_oid=None, origin: str = "intent",
                              entry_cost: Optional[dict] = None) -> Position:
        sl = _sl_price(intent["sl_mode"], intent.get("suggested_sl_price"),
                       intent["strategy_type"], intent["is_long"], entry_price)
        swing = intent.get("suggested_sl_price") \
            if intent["sl_mode"] in ("swing_low", "swing_high") else None
        return Position(
            asset=intent["asset"], entry_price=entry_price, entry_size_coin=size,
            remaining_size_coin=size, entry_size_usd=size * entry_price,
            entry_time_ms=int(entry_time_ms),
            tp_levels_remaining=_normalize_tp_levels(intent["tp_levels"]),
            initial_sl_price=sl, current_sl_price=sl,
            strategy_type=intent["strategy_type"], leverage=intent["leverage"],
            is_long=intent["is_long"], entry_swing_price=swing,
            sl_mode=intent["sl_mode"], risk_usd=intent.get("risk_usd"),
            indicators_snapshot=intent.get("indicators_snapshot"),
            entry_cost=entry_cost,
            fills_since_ms=int(intent["sent_ms"]) - FILLS_LOOKBACK_MS,
            entry_oid=entry_oid, origin=origin,
        )

    def _drop_entry_intent(self, asset: str):
        self.journal["pending_entries"].pop(asset, None)
        self._save_state()

    def _resolve_entry_now(self, asset: str) -> bool:
        """Right after an entry whose outcome is unknown. True iff the position
        is open and managed. If the exchange cannot be read now, the intent
        stays and sync_with_exchange resolves it next cycle."""
        intent = self.journal["pending_entries"].get(asset)
        if intent is None:
            return asset in self.positions
        try:
            exch = self._exchange_positions(self.info.user_state(HYPERLIQUID_ACCOUNT))
        except Exception as e:
            logger.warning(f"Entry {asset}: exchange unreadable ({e}); intent kept")
            return False
        self._resolve_pending_entry(intent, exch.get(asset))
        return asset in self.positions

    def _resolve_pending_entry(self, intent: dict, exch_pos: Optional[dict]):
        """Decide what became of an entry intent, from the exchange only."""
        asset = intent["asset"]
        open_dir = "Open Long" if intent["is_long"] else "Open Short"
        close_dir = "Close Long" if intent["is_long"] else "Close Short"
        since = int(intent["sent_ms"]) - FILLS_LOOKBACK_MS
        if exch_pos is not None and (float(exch_pos["szi"]) > 0) == intent["is_long"]:
            fills = self._query_fills(since) or []
            opens = [f for f in fills if f.get("coin") == asset and f.get("dir") == open_dir
                     and f.get("cloid") in (None, intent["cloid"])]
            entry_ms = min((int(f["time"]) for f in opens), default=int(intent["sent_ms"]))
            pos = self._position_from_intent(
                intent, float(exch_pos["entryPx"]), abs(float(exch_pos["szi"])), entry_ms,
                entry_oid=opens[0].get("oid") if opens else None)
            self.positions[asset] = pos
            self.journal["pending_entries"].pop(asset, None)
            self._save_state()
            self._sync_stop_losses([asset], "ENTRY RECOVERY")
            logger.warning(f"Entry {asset} recovered from its saved intent: "
                           f"{pos.entry_size_coin} @ {pos.entry_price}")
            self._alert(f"Entry {asset} recovered from its saved intent "
                        f"({pos.entry_size_coin} @ {pos.entry_price}), stop placed",
                        "entry_recovered")
            return
        status = self._order_status(intent.get("cloid"))
        # "absent" right after a send can be an order still in flight: wait out
        # the grace period before trusting it; "terminal" is final at once.
        settled = int(time.time() * 1000) - int(intent["sent_ms"]) > UNSETTLED_GRACE_MS
        if status == "terminal" or (status == "absent" and settled):
            logger.info(f"Entry intent {asset}: order never filled ({status}); dropped")
            self._drop_entry_intent(asset)
            return
        if exch_pos is not None:
            # The opposite direction is open and our order did fill or may still:
            # keep the intent (the orphan step skips it) and say so.
            self._alert_throttled(f"entry:{asset}", f"Entry intent {asset}: the exchange "
                                  f"holds the opposite direction; intent kept, check it",
                                  "entry_conflict")
            return
        if status == "filled":
            # Filled and already flat again (e.g. a rollback before a crash):
            # record the round trip from the fills, once both legs are visible.
            fills = self._query_fills(since)
            if fills is None:
                return
            opens = [f for f in fills if f.get("coin") == asset and f.get("dir") == open_dir
                     and f.get("cloid") == intent["cloid"]]
            if not opens:
                return
            first = min(int(f["time"]) for f in opens)
            closes = [f for f in fills if f.get("coin") == asset and f.get("dir") == close_dir
                      and int(f["time"]) >= first]
            open_sz = sum(float(f["sz"]) for f in opens)
            if sum(float(f["sz"]) for f in closes) + self._dust(asset) < open_sz:
                return  # exchange state lags the fills: wait
            px = _costs.vwap([(float(f["sz"]), float(f["px"])) for f in opens])
            pos = self._position_from_intent(intent, px, open_sz, first,
                                             entry_oid=opens[0].get("oid"))
            self.positions[asset] = pos
            self.journal["pending_entries"].pop(asset, None)
            self._save_state()
            self._settle(pos, 0.0, "exchange_close")
            return
        if time.time() * 1000 - int(intent["sent_ms"]) > UNSETTLED_GRACE_MS:
            self._alert_throttled(f"entry:{asset}", f"Entry intent {asset}: outcome still "
                                  f"unknown; not resent, checked every cycle", "entry_unknown")

    def _order_status(self, cloid: Optional[str]) -> Optional[str]:
        """'absent' (exchange never saw it), 'filled', 'terminal' (cancelled or
        rejected without filling) or None (cannot tell yet)."""
        return self._query_order(cloid)[0]

    def _query_order(self, cloid: Optional[str]) -> tuple:
        """(status as _order_status gives it, the order's oid or None)."""
        info = getattr(self, "info", None)
        if not cloid or info is None:
            return None, None
        try:
            r = info.query_order_by_cloid(HYPERLIQUID_ACCOUNT, Cloid.from_str(cloid))
        except Exception as e:
            logger.warning(f"Order status query failed for {cloid}: {e}")
            return None, None
        if not isinstance(r, dict):
            return None, None
        if r.get("status") == "unknownOid":
            return "absent", None
        order = r.get("order") or {}
        oid = (order.get("order") or {}).get("oid")
        st = str(order.get("status") or "")
        if st == "filled":
            return "filled", oid
        if not st or st in ("open", "triggered"):
            return None, oid
        return "terminal", oid

    @staticmethod
    def _is_price_error(text: str) -> bool:
        """Heuristic: does an exchange rejection string indicate a price/precision
        problem? If so a retry must use a ROUNDER price — re-sending the same value
        would fail identically. Otherwise the failure is treated as transient."""
        t = (text or "").lower()
        return any(k in t for k in ("price", "tick", "significant", "decimal"))
    def _submit_sl_order(self, asset: str, size: float, px: float, is_long: bool):
        """Submit ONE reduce-only stop-market order. No rounding/retry here.

        Returns (oid, reason, price_error):
          * success      → (int oid, None, False)
          * placed/acted → (None, None, False)   e.g. immediate fill, no resting oid
          * failure      → (None, reason str, price_error bool)
        The reason is ALWAYS surfaced (logged) — a precision rejection comes back as
        status="ok" with an in-band {"error": ...} status, which used to be swallowed.
        """
        try:
            result = self.exchange.order(
                asset,
                not is_long,            # opposite side
                size,
                px,                     # limit_px → float_to_wire (must be float, not str)
                {"trigger": {"isMarket": True, "triggerPx": px, "tpsl": "sl"}},
                reduce_only=True,
                cloid=Cloid.from_str(_new_stop_cloid()),
            )
        except Exception as e:
            # Transport/signing exception — transient, retry the same value.
            logger.exception(f"SL order exception for {asset} @ {px}: {e}")
            return None, f"exception: {e}", False

        if result.get("status") != "ok":
            logger.error(f"SL order non-ok for {asset} @ {px}: {result}")
            return None, f"status={result.get('status')} {result}", self._is_price_error(str(result))

        statuses = result.get("response", {}).get("data", {}).get("statuses", [])
        # In-band rejection (the previously-swallowed case): status ok but the order
        # was rejected, e.g. {"error": "Order has invalid price."}. ALWAYS log it.
        err = next((s["error"] for s in statuses if isinstance(s, dict) and "error" in s), None)
        if err:
            logger.error(f"SL order rejected for {asset} @ {px}: {err}")
            return None, str(err), self._is_price_error(str(err))

        resting = next((s["resting"] for s in statuses if isinstance(s, dict) and "resting" in s), None)
        if resting:
            return int(resting["oid"]), None, False

        # Immediate fill on submit (rare for a stop): the SL acted rather than
        # resting. Not a failure — there's just no resting oid to track.
        filled = next((s["filled"] for s in statuses if isinstance(s, dict) and "filled" in s), None)
        if filled:
            oid = filled.get("oid")
            logger.warning(f"SL for {asset} filled immediately on submit: {filled}")
            return (int(oid) if oid else None), None, False

        logger.error(f"SL order unexpected response for {asset} @ {px}: {result}")
        return None, f"no resting/error/filled in statuses: {statuses}", False
    def _place_stop_loss(self, asset: str, size: float, trigger_price: float,
                         is_long: bool = True) -> Optional[int]:
        """Place a hard (reduce-only stop-market) SL: long → sell when price <=
        trigger; short → buy when price >= trigger. Returns the resting oid, or None.

        The trigger/limit price is rounded to Hyperliquid's wire-precision rule via
        _round_price BEFORE sending — exchange.order does NOT auto-round the way the
        SDK's market_open does (Bug: unrounded triggers like 1663.452 / 67.54062 were
        rejected in-band and the SL silently never landed). Rounding here covers ALL
        callers (entry, reconcile, BE-stop) in one place.

        On failure we retry ONCE, but never re-send the identical request that just
        failed for a price reason: a precision rejection retries with a rounder price;
        a transient error retries the same price after a short pause. If the retry
        also fails we log the reason, fire a Telegram alert, and return None — the
        entry is NOT rolled back (the soft SL in manage_open_positions still covers).
        """
        # Bug B: float_to_wire formats every price with f"{x:.8f}" and raises on a
        # str, so the price MUST be a float. _round_price float()-coerces and rounds.
        px = self._round_price(asset, trigger_price)

        oid, reason, price_error = self._submit_sl_order(asset, size, px, is_long)
        if oid is not None:
            return oid
        if reason is None:
            return None  # placed/acted but no trackable oid — not a failure

        # --- conditional retry: only in a way that can actually succeed ---
        if price_error:
            # Precision/tick rejection — the same value would fail again. Retry with
            # a more aggressively rounded price (4 sig figs / one fewer decimal).
            retry_px = self._round_price_aggressive(asset, px)
            logger.warning(
                f"SL retry (price) {asset}: {px} rejected ({reason}) → retry @ {retry_px}"
            )
        else:
            # Transient (network/timeout/exception/non-price) — same price, brief pause.
            retry_px = px
            logger.warning(
                f"SL retry (transient) {asset}: {reason} → retry @ {retry_px} after 1s"
            )
            time.sleep(1)

        oid, reason, _ = self._submit_sl_order(asset, size, retry_px, is_long)
        if oid is not None:
            return oid
        if reason is None:
            return None

        logger.error(
            f"⚠️ Hard SL placement failed for {asset}: {reason} "
            f"(size={size}, trigger={px}) — relying on soft SL"
        )
        self._alert_sl_placement_failed(asset, reason)
        return None
    # ------------------------------------------------------------ stale stops

    _GONE = ("never placed", "already canceled", "already cancelled", "filled")

    def _stop_size(self, pos: Position) -> float:
        """Size a new hard stop covers: what the bot manages, but never more
        than this position's last synced exchange size (an exit awaiting its
        fills may already have made it flat)."""
        seen = self.__dict__.get("_exch_seen", {}).get(pos.position_id)
        return pos.remaining_size_coin if seen is None else min(pos.remaining_size_coin, seen)

    @staticmethod
    def _stop_oids(pos: Position) -> set:
        return ({pos.sl_oid} if pos.sl_oid is not None else set()) | set(pos.past_sl_oids)

    def _stale_oids(self) -> set:
        return {int(s["oid"]) for s in self.journal["stale_stops"]}

    def _retire_stop(self, pos: Position, save: bool = True):
        """The position's own stop is no longer wanted (the position is flat,
        or the stop is being replaced). Saved as a stale stop BEFORE the cancel,
        so a failed cancel or a crash is retried from disk; only this oid, which
        the bot placed or adopted as this position's stop, is ever cancelled."""
        if pos.sl_oid is None:
            return
        if int(pos.sl_oid) not in self._stale_oids():
            self.journal["stale_stops"].append(
                {"asset": pos.asset, "oid": int(pos.sl_oid),
                 "position_id": pos.position_id, "since_ms": int(time.time() * 1000)})
        pos.past_sl_oids.append(int(pos.sl_oid))
        pos.sl_oid = None
        if save:
            self._save_state()
            self._cancel_stale_stops(pos.asset)

    def _sweep_bot_stops(self):
        """A stop the bot placed (bot cloid) on a coin it no longer manages, or
        beside the stop a position already holds, is stale even if the journal
        never learned of it (e.g. lost before this version): mark and cancel it.
        A coin whose position has no stop recorded is left alone, so a stop
        placed just before a crash is adopted, never cancelled."""
        info = getattr(self, "info", None)
        if DRY_RUN or info is None:
            return
        try:
            orders = [o for o in info.frontend_open_orders(HYPERLIQUID_ACCOUNT) or []
                      if o.get("reduceOnly") and o.get("isTrigger") and _is_bot_stop(o)]
        except Exception as e:
            logger.warning(f"Open orders unreadable; stale-stop sweep skipped: {e}")
            return
        stale = self._stale_oids()
        added = False
        for o in orders:
            coin, oid = o.get("coin"), int(o["oid"])
            pos = self.positions.get(coin)
            if oid in stale or coin in self.journal["pending_entries"]:
                continue
            if pos is None or (pos.sl_oid is not None and pos.sl_oid != oid):
                self.journal["stale_stops"].append(
                    {"asset": coin, "oid": oid, "position_id": None,
                     "since_ms": int(time.time() * 1000)})
                stale.add(oid)
                added = True
                logger.warning(f"{coin}: bot stop {oid} is held by no position; cancelling")
        if added:
            self._save_state()
            self._cancel_stale_stops()

    def _cancel_stale_stops(self, asset: Optional[str] = None) -> bool:
        """Cancel every stale stop (of `asset`, or all). Success, or the
        exchange answering the order is already gone, counts as done; anything
        else keeps it for the next call. Returns True when none is left for
        `asset` (or at all)."""
        stale = self.journal["stale_stops"]
        todo = [s for s in stale if asset is None or s["asset"] == asset]
        if not todo or DRY_RUN or getattr(self, "exchange", None) is None:
            return not todo or DRY_RUN
        changed = False
        for s in todo:
            try:
                r = self.exchange.cancel(s["asset"], int(s["oid"]))
            except Exception as e:
                logger.warning(f"Stale stop {s['asset']} oid={s['oid']}: cancel failed ({e}); retry later")
                self._alert_throttled(f"stale:{s['oid']}", f"{s['asset']}: old stop "
                                      f"{s['oid']} not cancelled yet ({e}); retrying. No new "
                                      f"entry on {s['asset']} until it is gone.", "stale_stop")
                continue
            statuses = ((r or {}).get("response") or {}).get("data", {}).get("statuses") \
                if isinstance(r, dict) else None
            st = (statuses or [None])[0]
            ok = isinstance(r, dict) and r.get("status") == "ok" and (
                st == "success" or (isinstance(st, dict) and any(
                    g in str(st.get("error", "")).lower() for g in self._GONE)))
            if ok:
                stale.remove(s)
                changed = True
                logger.info(f"Stale stop {s['asset']} oid={s['oid']} cancelled ({st})")
            else:
                logger.warning(f"Stale stop {s['asset']} oid={s['oid']}: cancel answer {r!r}; retry later")
                self._alert_throttled(f"stale:{s['oid']}", f"{s['asset']}: old stop "
                                      f"{s['oid']} not cancelled ({r!r}); retrying.", "stale_stop")
        if changed:
            self._save_state()
        return not any(asset is None or s["asset"] == asset for s in stale)

    # ------------------------------------------------------------------ manage
    def manage_open_positions(self, current_prices: dict[str, float],
                              prices_time_ms: Optional[int] = None):
        """Check each position untuk TP/SL/max-hold/structure-break.

        Each position is handled on its own: an error on one is logged and
        alerted and never stops the others or repeats work already done for
        them (an exit is removed from state the moment it is confirmed).

        `prices_time_ms`: when current_prices was fetched (all_mids) — logged as
        the exit decision timestamp only; no decision reads it."""
        failed = None
        for asset, pos in list(self.positions.items()):
            if asset not in current_prices:
                continue
            try:
                self._manage_position(pos, current_prices[asset], prices_time_ms)
            except Exception as e:
                failed = failed or type(e).__name__
                logger.exception(f"Managing {asset} failed: {e} — other positions continue")
                self._alert_throttled(f"manage:{asset}", f"Managing {asset} failed: {e}",
                                      "manage_error")
        self._flush_outbox()
        if failed:
            try:
                from monitoring.health import HealthMonitor
                HealthMonitor().on_error(error_type=failed)
            except Exception:
                pass

    def _manage_position(self, pos: Position, current_price: float,
                         prices_time_ms: Optional[int]):
        asset = pos.asset
        if pos.pending_exit and not DRY_RUN:
            return  # an order's outcome is unknown: sync_with_exchange settles it first
        if pos.be_stop_pending:
            self._apply_be_stop(pos)
        pct_change = self._direction_pct_change(pos, current_price)
        # Observability only (MFE/MAE) — reads already-available current_price,
        # NO decision below may use these. Behavior-neutral.
        pos.max_favorable_pct = max(pos.max_favorable_pct, pct_change)
        pos.max_adverse_pct = min(pos.max_adverse_pct, pct_change)
        time_held_hours = (time.time() * 1000 - pos.entry_time_ms) / 3600_000

        if time_held_hours >= self._max_hold_hours(pos):
            favors_hold = self._psar_favors_hold(pos)
            if favors_hold and time_held_hours < PSAR_HOLD_MAX_HOURS:
                logger.info(f"⏳ HOLD_EXTEND {asset}: {time_held_hours:.1f}h, PSAR still favors "
                            f"{'long' if pos.is_long else 'short'} — holding (TP/SL still active)")
                # fall through to SL/TP checks; do NOT continue
            else:
                reason = "max_hold_ceiling" if favors_hold else "max_hold_psar_flip"
                logger.info(f"⏰ MAX_HOLD {asset}: {time_held_hours:.1f}h close ({reason})")
                # Leaves state ONLY on a confirmed close (Bug C: no phantom close).
                self._close_full_position(asset, reason, current_price,
                                          decision_time_ms=prices_time_ms)
                return

        if self._sl_triggered(pos, current_price):
            logger.warning(
                f"🛑 SL TRIGGERED {asset}: ${current_price:.4f} vs SL ${pos.current_sl_price:.4f}"
            )
            reason = "sl" if pos.tp_hit_count == 0 else "be_stop"
            if pos.sl_mode in ("swing_low", "swing_high"):
                reason = "structure_break"
            # Leaves state ONLY on a confirmed close (Bug C: no phantom close).
            self._close_full_position(asset, reason, current_price,
                                      decision_time_ms=prices_time_ms)
            return

        # TP iterate. Format normalisasi: (pct, sell_frac, post_action)
        for i, level in enumerate(pos.tp_levels_remaining):
            tp_pct, sell_pct = level[0], level[1]
            post_action = level[2] if len(level) > 2 else None
            if pct_change >= tp_pct:
                is_last_tp = (i == len(pos.tp_levels_remaining) - 1)
                ok = self._execute_partial_tp(asset, sell_pct, tp_pct, current_price, is_last_tp,
                                              decision_time_ms=prices_time_ms,
                                              level_index=i, post_action=post_action)
                if not ok:
                    # Nothing sold, or the outcome is being checked on the
                    # exchange: TP level and SL stay unchanged for now.
                    logger.warning(
                        f"TP +{tp_pct}% for {asset} not executed — "
                        f"tp_levels/SL unchanged, will retry next cycle"
                    )
                break

    def _execute_partial_tp(self, asset: str, sell_pct: float, tp_label: float,
                             current_price: float, is_last_tp: bool = False,
                             decision_time_ms: Optional[int] = None,
                             level_index: int = 0, post_action=None) -> bool:
        """Execute one partial take-profit. `sell_pct` is a fraction of the CURRENT
        remaining_size_coin (not the original size).

        Order of operations (defect A):
          1. the intent (size, TP level, client order id) is saved,
          2. the IOC is sent,
          3. on an acknowledged fill, position state (remaining size = what
             actually filled, TP level, BE flag) and the exit record go to disk
             in ONE save, before any logging,
          4. the record is then written to SQLite / tax CSV / HealthMonitor by
             the outbox, which retries failures and never sells.

        Returns True only when something was sold. A rejected order (top-level
        error OR status "ok" with an in-band {"error": ...}) changes nothing. An
        unknown outcome (exception, unparseable answer) keeps the intent: the
        next sync asks the exchange (position, fills, order status) before any
        new sale. The last TP is recorded as a full close only once the
        exchange confirms the coin flat (finding 7); otherwise the remainder
        stays managed with the last level kept."""
        pos = self.positions[asset]
        if pos.pending_exit:
            return False
        size_to_sell = self._round_size(asset, pos.remaining_size_coin * sell_pct)

        if size_to_sell <= 0:
            logger.warning(f"TP size rounded to 0 for {asset}, skipping")
            return False

        next_count = pos.tp_hit_count + 1
        tp_label_str = f"tp{next_count}"
        be = post_action == "breakeven" or (
            post_action is None and USE_BREAKEVEN_AFTER_TP1 and next_count == 1)
        cloid = _new_cloid()
        book = None if DRY_RUN else self._snapshot_book(asset, _costs.BOOK_BEFORE_SEND)
        send_ms = int(time.time() * 1000)
        self._begin_exit(pos, "partial", tp_label_str, current_price, decision_time_ms,
                         send_ms, book, cloid=cloid, size=size_to_sell,
                         tp_index=level_index, tp_count=next_count, last=is_last_tp, be=be)

        if DRY_RUN:
            logger.info(
                f"[DRY_RUN] TP{next_count} sell {sell_pct*100:.0f}% of remaining "
                f"{asset} @ +{tp_label}%"
            )
            self._settle(pos, pos.remaining_size_coin - size_to_sell, tp_label_str,
                         response_fills=[(size_to_sell, current_price, None)])
            self._apply_be_stop(pos)
            return True

        try:
            result = self.exchange.market_close(asset, sz=size_to_sell, cloid=Cloid.from_str(cloid))
        except Exception as e:
            logger.warning(
                f"⚠️ TP execution for {asset} raised (intended sell {size_to_sell} "
                f"@ +{tp_label}%): {e} — outcome unknown, NOT resent; the exchange "
                f"is checked next cycle"
            )
            return False

        outcome, detail = _parse_order_response(result)
        if outcome == "rejected":
            pos.pending_exit = None
            self._save_state()
            logger.warning(
                f"⚠️ TP execution NOT confirmed for {asset} (intended sell "
                f"{size_to_sell} @ +{tp_label}%, result={result!r}) — nothing sold, "
                f"TP NOT advanced, retry next cycle"
            )
            return False
        if outcome == "unknown":
            logger.warning(f"⚠️ TP {asset}: unreadable answer {result!r} — outcome unknown, "
                           f"NOT resent; the exchange is checked next cycle")
            return False

        filled = sum(sz for sz, _, _ in detail)
        expected_left = max(0.0, pos.remaining_size_coin - filled)
        exch_left = expected_left
        if is_last_tp and expected_left <= self._dust(asset):
            # Finding 7: confirm flat on the exchange before calling it closed.
            seen = self._exchange_size(asset)
            exch_left = seen if seen is not None and seen <= expected_left + self._dust(asset) \
                else None
        self._settle(pos, exch_left, tp_label_str, response_fills=detail)
        self._apply_be_stop(pos)
        logger.info(
            f"✅ TP_HIT {asset} +{tp_label}%: sold {filled}, "
            f"remaining {pos.remaining_size_coin:.4f}"
        )
        return True

    def _apply_be_stop(self, pos: Position):
        """Move the stop to breakeven after a TP that asks for it. The flag is
        saved with the TP itself, so a crash in between still moves it later;
        it stays set (retried next cycle) while the new stop cannot be placed."""
        if not pos.be_stop_pending or self.positions.get(pos.asset) is not pos:
            return
        pos.be_stop_pending = not self._update_stop_loss(pos, pos.entry_price)
        self._save_state()

    def _exchange_size(self, asset: str) -> Optional[float]:
        """Absolute size open on the exchange for `asset` (0.0 when none), or
        None when it cannot be read."""
        info = getattr(self, "info", None)
        if info is None:
            return None
        try:
            positions = self._exchange_positions(info.user_state(HYPERLIQUID_ACCOUNT))
        except Exception as e:
            logger.warning(f"Position query failed for {asset}: {e}")
            return None
        p = positions.get(asset)
        return abs(float(p["szi"])) if p else 0.0

    def _update_stop_loss(self, pos: Position, new_sl_price: float) -> bool:
        """Move the hard stop: place the new one FIRST and retire the old one
        only once the new one rests, so the position is never without a stop.
        The soft SL moves at once. Returns False when the new stop could not be
        placed (the old one is kept)."""
        remaining_size = self._round_size(pos.asset, pos.remaining_size_coin)
        if remaining_size <= 0:
            logger.warning(f"No remaining size for {pos.asset}, skip SL update")
            return True

        pos.current_sl_price = new_sl_price
        if DRY_RUN:
            logger.info(f"[DRY_RUN] Update SL {pos.asset}: → ${new_sl_price:.4f}")
            return True

        new_oid = self._place_stop_loss(pos.asset, remaining_size, new_sl_price, pos.is_long)
        if new_oid is None:
            logger.error(f"BE_STOP {pos.asset}: new stop not placed; old stop kept, retry next cycle")
            return False
        if pos.sl_oid:
            self._retire_stop(pos, save=False)
        pos.sl_oid = new_oid
        self._save_state()
        self._cancel_stale_stops(pos.asset)
        logger.info(f"📐 BE_STOP {pos.asset}: SL → ${new_sl_price:.4f} (size={remaining_size})")
        return True
    def _is_position_flat(self, asset: str) -> Optional[bool]:
        """Re-query the exchange and report whether `asset` has no open position.

        Returns:
          True  → asset absent or szi == 0 (definitively flat).
          False → asset still open (szi != 0) OR the re-query failed (we cannot
                  confirm closed, so conservatively treat as NOT flat → retry).
          None  → no info client available (e.g. a unit-test harness built via
                  object.__new__ without `self.info`). A live OrderManager ALWAYS
                  has self.info (set in __init__), so None never occurs in
                  production; callers fall back to the SDK status in that case.
        """
        info = getattr(self, "info", None)
        if info is None:
            return None
        try:
            user_state = info.user_state(HYPERLIQUID_ACCOUNT)
        except Exception as e:
            logger.warning(f"Flat-check query failed for {asset}: {e}")
            return False
        for p in (user_state or {}).get("assetPositions", []):
            position = p.get("position", {})
            if position.get("coin") == asset:
                try:
                    return float(position.get("szi", 0) or 0) == 0
                except (TypeError, ValueError):
                    return False
        return True  # not present in assetPositions → flat
    def _close_confirmed(self, asset: str, result) -> bool:
        """True iff a close attempt is confirmed. The exchange re-query
        (_is_position_flat) is the definitive signal — it catches partial/zero
        fills that still report status="ok". Only when no info client is present
        (None) do we fall back to the SDK status check, mirroring the
        _execute_partial_tp pattern (`result.get("status") == "ok"`)."""
        flat = self._is_position_flat(asset)
        if flat is None:
            return bool(result) and result.get("status") == "ok"
        return flat
    def _attempt_close_until_flat(self, asset: str,
                                  fills_out: Optional[list] = None) -> bool:
        """Market-close `asset`, retrying up to CLOSE_MAX_ATTEMPTS until the
        exchange confirms it flat. Returns True iff confirmed closed. Does NOT
        mutate self.positions or write the trade log — the caller decides what to
        do with the result (Bug C: never record a close that isn't confirmed).
        `fills_out` collects (size, price, oid) of every acknowledged fill."""
        for attempt in range(1, self.CLOSE_MAX_ATTEMPTS + 1):
            result = None
            try:
                result = self.exchange.market_close(asset)
            except Exception as e:
                logger.warning(
                    f"market_close {asset} attempt {attempt}/{self.CLOSE_MAX_ATTEMPTS} "
                    f"raised: {e}"
                )
            if fills_out is not None:
                outcome, detail = _parse_order_response(result)
                if outcome == "filled":
                    fills_out.extend(detail)
            if self._close_confirmed(asset, result):
                if attempt > 1:
                    logger.info(f"{asset} close confirmed on attempt {attempt}")
                return True
            status = result.get("status") if isinstance(result, dict) else None
            logger.warning(
                f"⚠️ Close NOT confirmed for {asset} "
                f"(attempt {attempt}/{self.CLOSE_MAX_ATTEMPTS}, status={status}) — "
                f"position may still be open on exchange"
            )
            if attempt < self.CLOSE_MAX_ATTEMPTS:
                time.sleep(self.CLOSE_RETRY_SLEEP_SEC)
        return False

    def _alert_close_failed(self, asset: str, reason: str, retained: bool):
        """Telegram alert when a close could not be confirmed after all retries."""
        tail = ("kept in state for retry" if retained
                else "position was NOT in managed state")
        logger.error(
            f"CLOSE FAILED {asset} after {self.CLOSE_MAX_ATTEMPTS} attempts — {tail} "
            f"(reason={reason})"
        )
        try:
            from notifications.telegram import notify_critical_error
            notify_critical_error(
                f"⚠️ CLOSE FAILED {asset} after {self.CLOSE_MAX_ATTEMPTS} attempts — "
                f"position may still be open on exchange, {tail}. reason={reason}",
                "close_failed",
            )
        except Exception as alert_err:
            logger.warning(f"Failed to send close-failed alert for {asset}: {alert_err}")
    def _alert_sl_placement_failed(self, asset: str, reason: str = None):
        """Telegram alert when a hard SL order could not be placed (Bug B).

        The entry is NOT rolled back — the soft SL in manage_open_positions() still
        protects the position — but we surface the gap (with the exchange's exact
        rejection reason when known) so it isn't silent."""
        detail = f": {reason}" if reason else ""
        try:
            from notifications.telegram import notify_critical_error
            notify_critical_error(
                f"⚠️ Hard SL placement failed for {asset}{detail} — relying on soft SL",
                "sl_placement_failed",
            )
        except Exception as alert_err:
            logger.warning(
                f"Failed to send SL-placement-failed alert for {asset}: {alert_err}"
            )
    def _close_full_position(self, asset: str, reason: str, current_price: float,
                             decision_time_ms: Optional[int] = None) -> bool:
        """Close the full remaining position. Returns True ONLY when the close is
        confirmed flat on the exchange.

        The exit row is written by _settle from the exchange fills (real price,
        size, time and fee), once per exit key, after the state change is saved.
        On an unconfirmed close the position is KEPT, whatever did fill is
        recorded, and an alert is sent (Bug C fix: never a phantom close)."""
        pos = self.positions.get(asset)
        if pos is None:
            return False
        if pos.pending_exit and not DRY_RUN:
            return False
        # Cost logging: non-stops snapshot the book just before the send
        # (≤250 ms); stops take no snapshot at all — a stop never waits.
        book = None
        if not DRY_RUN and reason not in STOP_CLOSE_REASONS:
            book = self._snapshot_book(asset, _costs.BOOK_BEFORE_SEND)
        send_ms = int(time.time() * 1000)
        self._begin_exit(pos, "full", reason, current_price, decision_time_ms, send_ms, book)

        if DRY_RUN:
            logger.info(f"[DRY_RUN] Close {asset}: {reason}")
            self._settle(pos, 0.0, reason,
                         response_fills=[(pos.remaining_size_coin, current_price, None)])
            return True

        fills: list = []
        if self._attempt_close_until_flat(asset, fills_out=fills):
            logger.info(f"✅ CLOSED {asset}: {reason}")
            self._settle(pos, 0.0, reason, response_fills=fills)
            return True

        left = self._exchange_size(asset)
        if left is not None and self.positions.get(asset) is pos:
            self._settle(pos, left, reason, response_fills=fills)
            if self.positions.get(asset) is pos:
                pos.pending_exit = None   # reduce-only close: a resend can never over-sell
                self._save_state()
        self._alert_close_failed(asset, reason, retained=True)
        return False

    # ------------------------------------------------------------ exit journal

    def _begin_exit(self, pos: Position, kind: str, reason: str, decision_px,
                    decision_ms, send_ms, book=None, **extra):
        """Write-ahead intent, saved BEFORE the order is sent. If this save fails
        the order is not sent. A crash or lost answer after the send is settled
        from the exchange, never by sending again blindly."""
        pos.pending_exit = {"seq": pos.exit_seq + 1, "kind": kind, "reason": reason,
                            "decision_px": decision_px, "decision_ms": decision_ms,
                            "send_ms": send_ms, "book": book, **extra}
        self._save_state()

    def _query_fills(self, since_ms: int) -> Optional[list]:
        """Account fills from `since_ms` on (paged), or None if unreadable."""
        info = getattr(self, "info", None)
        if DRY_RUN or info is None:
            return None

        def post(payload):
            return info.user_fills_by_time(HYPERLIQUID_ACCOUNT, payload["startTime"],
                                           payload.get("endTime"))
        try:
            return _fills.fetch_fills_by_time(HYPERLIQUID_ACCOUNT, int(since_ms), post=post)
        except Exception as e:
            logger.warning(f"Fill history query failed: {e}")
            return None

    def _new_close_fills(self, pos: Position, fills: list) -> list:
        """Closing fills of this position not yet attributed to a recorded exit."""
        want = "Close Long" if pos.is_long else "Close Short"
        tids, oids = set(pos.seen_tids), set(pos.seen_oids)
        return [f for f in fills
                if f.get("coin") == pos.asset and f.get("dir") == want
                and int(f.get("time", 0)) >= pos.fills_since_ms
                and f.get("tid") not in tids and f.get("oid") not in oids]

    def _entry_fee(self, pos: Position, fills: Optional[list]) -> tuple:
        """(entry fee USD, from fills?). Uses the entry order's own fills; the
        window starts before the entry was sent, so the fill is never missed."""
        want = "Open Long" if pos.is_long else "Open Short"
        opens = [f for f in fills or []
                 if f.get("coin") == pos.asset and f.get("dir") == want
                 and int(f.get("time", 0)) >= pos.fills_since_ms
                 and (pos.entry_oid is None or f.get("oid") == pos.entry_oid)]
        if opens:
            return sum(float(f.get("fee") or 0.0) for f in opens), True
        return pos.entry_size_usd * TAKER_FEE_RATE, False

    def _dust(self, asset: str) -> float:
        try:
            return 0.5 * 10 ** -int(self._sz_decimals(asset))
        except Exception:
            return 1e-9

    def _settle(self, pos: Position, exch_size: Optional[float], reason: Optional[str] = None,
                response_fills: Optional[list] = None, settle_now: bool = False) -> str:
        """Record what the exchange has sold of `pos` and bring the position in
        line, one durable save per exit, then hand each record to the outbox.

        New closing fills are attributed by ORDER, never by time alone: the
        order of an open unresolved record (held aside until all of its fills
        are visible), the pending exit's own order (its cloid / oid), the
        position's stops (current and earlier sl_oids), and anything else. Each
        is its own exit with its own key, so a stop that fills while a TP answer
        is lost is two records, not one blended one.

        The history can lag the exchange. Nothing is recorded until what is
        visible (or an order answer) explains everything that left; a partial
        record would mark the order seen and lose its later fills. With
        `settle_now` (the grace has passed) the orders that are complete are
        recorded and the one still lagging becomes an unresolved record that
        remembers its order, resolved once its fills add up.

        exch_size       size still open on the exchange (None: unknown, so the
                        sale is recorded but the position is never closed here)
        response_fills  [(size, price, oid)] from order answers
        Returns "none", "recorded", "partial" (some fills visible, the rest
        lagging), "pending" (sold, no fill data yet) or "unavailable".
        """
        dust = self._dust(pos.asset)
        matched = False
        if exch_size is not None:
            exch_size = max(0.0, float(exch_size))
            if pos.remaining_size_coin - exch_size <= dust:
                if exch_size <= dust and pos.remaining_size_coin <= dust:
                    self._finish_position(pos, None, reason)
                    return "recorded"
                if not pos.unresolved_key:
                    return "none"
                matched = True      # only look for the fills of the unresolved exit

        fills = self._query_fills(pos.fills_since_ms)
        new = self._new_close_fills(pos, fills) if fills is not None else []
        resolved = self._try_resolve(pos, new, fills) if pos.unresolved_key else False
        if resolved:
            new = self._new_close_fills(pos, fills)
        held = self._held_fills(pos, new) if pos.unresolved_key else []
        new = [f for f in new if f not in held]
        if matched:
            return "recorded" if resolved else "none"

        pending = pos.pending_exit or {}
        stop_oids = self._stop_oids(pos)
        stop = [f for f in new if f.get("oid") in stop_oids]
        rest = [f for f in new if f not in stop]
        mine = self._pending_fills(pending, rest, response_fills)
        other = [f for f in rest if f not in mine]

        if exch_size is not None and fills is not None:
            drop = pos.remaining_size_coin - exch_size
            covered = sum(float(f["sz"]) for f in mine + other + stop)
            answered = self._answered(response_fills if pending else None)
            for oid, (sz, _px) in answered.items():
                seen = sum(float(f["sz"]) for f in mine if f.get("oid") == oid)
                covered += max(0.0, sz - seen)
            if not mine and pending and response_fills and \
                    all(o is None for _, _, o in response_fills):
                covered += sum(sz for sz, _, _ in response_fills)
            if covered < drop - dust:
                if settle_now:
                    self._settle_lagging(pos, exch_size, fills, mine, other, stop, reason)
                    return "recorded"
                if resolved:
                    return "recorded"
                logger.info(f"{pos.asset}: {drop} left the exchange, fills explain {covered} "
                            f"so far; waiting for the rest before recording")
                return "partial" if covered > dust else "pending"

        groups = []
        if mine:
            groups.append((mine, None, True))
        elif pending and response_fills:
            groups.append((None, None, True))
        if other:
            groups.append((other, "exchange_close" if pending else reason, False))
        if stop:
            groups.append((stop, "sl_exchange", False))
        if not groups:
            if resolved:
                return "recorded"
            if not pending and response_fills:
                groups.append((None, reason, False))
            else:
                return "unavailable" if fills is None else "pending"
        self._record_groups(pos, exch_size, fills, groups, response_fills, reason)
        return "recorded"

    def _record_groups(self, pos, exch_size, fills, groups, response_fills, reason):
        groups.sort(key=lambda g: min(int(f["time"]) for f in g[0]) if g[0] else 1 << 62)
        for group, group_reason, is_pending in groups:
            if self.positions.get(pos.asset) is not pos:
                break
            self._record_exit(pos, exch_size, fills, group, response_fills,
                              group_reason or reason, is_pending)

    def _settle_lagging(self, pos, exch_size, fills, mine, other, stop, reason):
        """The grace has passed and the visible fills still do not explain the
        drop. The order most likely still lagging (the pending exit, else the
        stop, else the other fills) becomes ONE unresolved record that keeps
        its order's identity and its visible fills; every other order, whose
        fills are complete, is recorded now."""
        pending = pos.pending_exit or {}
        groups, lag, ident = [], [], {"cloid": None, "oids": []}
        if pending:
            lag = mine
            ident["cloid"] = pending.get("cloid")
            ident["oids"] = sorted({f["oid"] for f in mine if f.get("oid") is not None})
            if other:
                groups.append((other, "exchange_close", False))
            if stop:
                groups.append((stop, "sl_exchange", False))
        elif stop:
            lag = stop
            ident["oids"] = sorted(self._stop_oids(pos))
            if other:
                groups.append((other, reason, False))
        elif other:
            lag = other
            ident["oids"] = sorted({f["oid"] for f in other if f.get("oid") is not None})
        if groups:
            # Recorded before the unresolved part: the pending intent keeps its
            # sequence number for the unresolved key.
            self._record_groups(pos, None if lag or pending else exch_size, fills,
                                groups, None, reason)
        if self.positions.get(pos.asset) is pos:
            self._make_unresolved(pos, exch_size, ident)

    def _held_fills(self, pos: Position, fills: list) -> list:
        """Visible fills of the open unresolved record's own order."""
        cloid = str(pos.unresolved_cloid or "").lower()
        oids = set(pos.unresolved_oids or [])
        if not cloid and not oids:
            return []
        return [f for f in fills
                if (cloid and str(f.get("cloid") or "").lower() == cloid)
                or f.get("oid") in oids]

    def _try_resolve(self, pos: Position, new: list, fills: Optional[list],
                     final: bool = False) -> bool:
        """Resolve the open unresolved record once all of its fills are
        visible: by its order identity when it has one, else (an exit the bot
        did not send) the oldest closing fills before its detection, up to its
        size. Returns True when resolved."""
        if pos.unresolved_cloid and not pos.unresolved_oids \
                and not any("cloid" in f for f in new):
            _st, oid = self._query_order(pos.unresolved_cloid)
            if oid is not None:
                pos.unresolved_oids = [oid]
        if pos.unresolved_cloid or pos.unresolved_oids:
            held = self._held_fills(pos, new)
            cap = pos.unresolved_size or 0.0
            ready = held and sum(float(f["sz"]) for f in held) >= cap - self._dust(pos.asset)
            late = held if ready else []
        else:
            late = self._late_fills(pos, new)
        if not late:
            return False
        self._resolve_unresolved(pos, late, final=final, fills=fills)
        return True

    @staticmethod
    def _answered(response_fills: Optional[list]) -> dict:
        """{oid: (total size, avg price)} from order answers that name an oid."""
        out = {}
        for sz, px, oid in response_fills or []:
            if oid is None:
                continue
            tot, avg = out.get(oid, (0.0, 0.0))
            out[oid] = (tot + sz, (tot * avg + sz * px) / (tot + sz) if tot + sz else px)
        return out

    def _pending_fills(self, pending: dict, fills: list, response_fills: Optional[list]) -> list:
        """The fills of the pending exit's own order. A full close owns every
        non-stop fill (it is meant to sell everything, over several attempts).
        A partial TP owns only fills of its cloid or of the oid its answer or
        an order-status query names; if neither can be read, all of them (the
        old behaviour, which cannot over-sell: the size still comes from fills)."""
        if not pending or not fills:
            return []
        cloid = pending.get("cloid")
        if pending.get("kind") != "partial" or not cloid:
            return list(fills)
        want = str(cloid).lower()
        oids = {o for _, _, o in response_fills or [] if o is not None}
        if not oids and not any("cloid" in f for f in fills):
            status, oid = self._query_order(cloid)
            if oid is not None:
                oids.add(oid)
            elif status is None:
                return list(fills)
        return [f for f in fills
                if str(f.get("cloid") or "").lower() == want or f.get("oid") in oids]

    def _late_fills(self, pos: Position, fills: list) -> list:
        """Fills of the exit recorded as unresolved: older than its detection,
        oldest first, up to its size. Fills of the pending exit never qualify."""
        cap = pos.unresolved_size if pos.unresolved_size is not None else float("inf")
        dust = self._dust(pos.asset)
        out, total = [], 0.0
        for f in sorted(fills, key=lambda f: (int(f["time"]), str(f.get("tid")))):
            if int(f["time"]) > pos.unresolved_until_ms:
                continue
            sz = float(f["sz"])
            if total + sz > cap + dust:
                break
            out.append(f)
            total += sz
        if cap != float("inf") and total < cap - dust:
            return []                # part of it still invisible: resolve it whole, later
        return out

    def _record_exit(self, pos: Position, exch_size: Optional[float], fills: Optional[list],
                     group: Optional[list], response_fills: Optional[list],
                     reason: Optional[str], is_pending: bool):
        """Write ONE exit (one order's fills, or the order answer when the
        history has nothing yet) and bring the position in line, in one save."""
        dust = self._dust(pos.asset)
        provisional = {}            # oid -> (answered size, price): fills not all visible
        if group:
            answered = self._answered(response_fills) if is_pending else {}
            legs, fee, est, hist_ms = [], 0.0, 0.0, 0
            for oid in sorted({f.get("oid") for f in group} | set(answered),
                              key=lambda o: (o is None, o or 0)):
                hist = [f for f in group if f.get("oid") == oid]
                seen = sum(float(f["sz"]) for f in hist)
                if oid in answered and seen < answered[oid][0] - dust:
                    sz, px = answered[oid]
                    legs.append((sz, px))
                    est += sz * px * TAKER_FEE_RATE
                    provisional[oid] = (sz, px)
                else:
                    legs += [(float(f["sz"]), float(f["px"])) for f in hist]
                    fee += sum(float(f.get("fee") or 0.0) for f in hist)
                    hist_ms = max([hist_ms] + [int(f["time"]) for f in hist])
            known_fee = fee
            fee = None if provisional else fee
            exit_ms = hist_ms if not provisional else max(hist_ms, int(time.time() * 1000))
            oids = sorted({f["oid"] for f in group if f.get("oid") is not None} | set(answered))
            tids = [f.get("tid") for f in group]
            source = "response" if provisional else "fills"
        else:
            legs = [(sz, px) for sz, px, _ in response_fills]
            fee = None
            known_fee, est, hist_ms = 0.0, 0.0, 0
            exit_ms = int(time.time() * 1000)
            oids = sorted({o for _, _, o in response_fills if o is not None})
            tids = []
            source = "simulated" if DRY_RUN else "response"
            if not DRY_RUN:
                provisional = self._answered(response_fills)

        size = sum(sz for sz, _ in legs)
        vwap = _costs.vwap(legs)
        remaining_after = max(0.0, pos.remaining_size_coin - size)
        # whole: this exit sells everything the bot holds, so it is the position's
        # closing record (entry fee, loss limits) even when the flat check could
        # not be read; final: flat is also confirmed, so the position goes now.
        whole = remaining_after <= dust and (exch_size is None or exch_size <= dust)
        final = whole and exch_size is not None

        pending = (pos.pending_exit or {}) if is_pending else {}
        seq = pending.get("seq") or pos.exit_seq + 1
        if pos.pending_exit and not is_pending and seq == pos.pending_exit.get("seq"):
            seq += 1
        key = f"{pos.position_id}:x{seq}"
        if self._stop_oids(pos) & set(oids):
            reason = "sl_exchange"          # the resting stop filled, whatever was pending
        elif pending.get("reason"):
            reason = pending["reason"]
        elif reason is None:
            reason = "exchange_close"
        notes = [] if whole else [f"partial; size_sold={size}"]
        exit_fee = fee if fee is not None else (
            known_fee + est if group else size * vwap * TAKER_FEE_RATE)
        if fee is None:
            notes.append("fee=estimate")
        entry_fee = 0.0
        if whole:
            entry_fee, actual = self._entry_fee(pos, fills)
            if not actual:
                notes.append("entry_fee=estimate")
        if pos.origin == "orphan":
            notes.append("orphan: strategy and entry metadata unknown")
        pnl_usd = self._compute_pnl_usd(pos, vwap, size)
        logger.info(f"FEE {pos.asset}: source={'actual' if fee is not None else 'estimate'} "
                    f"value=${exit_fee + entry_fee:.4f} kind={'full' if whole else 'partial'} "
                    f"size_sold={size} strat={pos.strategy_type} tp_hits={pos.tp_hit_count}")
        decision_px = pending.get("decision_px") if pending else pos.current_sl_price
        exit_cost = self._safe_cost(
            _costs.exit_cost, pos.is_long, decision_px,
            pending.get("decision_ms") or exit_ms, pending.get("send_ms"),
            pending.get("book"), vwap)
        trade = dict(
            asset=pos.asset,
            side=self._close_side(pos) if whole else self._partial_close_side(pos),
            size_coin=size, size_usd=size * vwap,
            entry_price=pos.entry_price, exit_price=vwap,
            entry_time_ms=pos.entry_time_ms, exit_time_ms=exit_ms,
            pnl_usd=pnl_usd, pnl_pct=self._compute_pnl_pct(pos, vwap),
            fees_usd=exit_fee + entry_fee, exit_reason=reason,
            notes="; ".join(notes) or None,
            strategy_type="unknown" if pos.origin == "orphan" else pos.strategy_type,
            leverage=pos.leverage, entry_swing_price=pos.entry_swing_price,
            indicators_snapshot=pos.indicators_snapshot,
            mfe_pct=pos.max_favorable_pct, mae_pct=pos.max_adverse_pct,
            run_mode="dry_run" if DRY_RUN else "live",
            cost=self._cost_columns(pos, exit_cost),
            record_key=key, exit_price_source=source, exit_oids=oids,
        )
        item = {"key": key, "trade": trade,
                "tax": {"event_type": "trade_close" if whole else "trade_partial_close",
                        "asset": pos.asset, "amount_usd": size * vwap, "pnl_usd": pnl_usd,
                        "notes": f"reason={reason}" + ("" if whole else f" sold={size}")},
                "health": {"pnl_usd": pnl_usd} if whole else None,
                "done": {}}

        pos.seen_tids.extend(tids)
        pos.seen_oids.extend(oids)
        pos.remaining_size_coin = remaining_after
        pos.exit_seq = max(pos.exit_seq, seq)
        pos.last_record_key, pos.last_record_pnl = key, pnl_usd
        pos.unsettled_since_ms = None
        if is_pending:
            if pending.get("kind") == "partial" and not (pending.get("last") and not final):
                pos.tp_hit_count = pending.get("tp_count", pos.tp_hit_count + 1)
                pos.tp_levels_remaining = pos.tp_levels_remaining[pending.get("tp_index", 0) + 1:]
                pos.be_stop_pending = bool(pending.get("be")) and not whole
            pos.pending_exit = None
        elif pos.pending_exit and pos.pending_exit.get("seq", 0) <= pos.exit_seq:
            pos.pending_exit["seq"] = pos.exit_seq + 1
        self.journal["outbox"].append(item)
        if provisional:
            self.journal["provisional"].append({
                "key": key, "asset": pos.asset,
                "dir": "Close Long" if pos.is_long else "Close Short",
                "since_ms": pos.fills_since_ms, "created_ms": int(time.time() * 1000),
                "oids": {str(o): [sz, px] for o, (sz, px) in provisional.items()},
                "known_fee": known_fee + entry_fee, "known_ms": hist_ms,
                "trade": dict(trade)})
        if final:
            self._finish_position(pos, item, reason, save=False)
        self._save_state()
        self._flush_outbox()
        if final:
            self._cancel_stale_stops(pos.asset)

    def _resolve_finished_unresolved(self):
        """A position that ended with an unresolved exit is gone from state; its
        snapshot waits here. When all that exit's fills (closing fills of the
        coin, older than its detection, not in an earlier record) are visible,
        the row is written once under the unresolved key."""
        pend = self.journal["unresolved"]
        if not pend or DRY_RUN:
            return
        fills = self._query_fills(min(int(d.get("fills_since_ms") or 0) for d in pend))
        if fills is None:
            return
        for d in list(pend):
            pos = Position.from_dict(d)
            i = pend.index(d)
            pend.remove(d)          # leaves in the same save that queues its record
            if not self._try_resolve(pos, self._new_close_fills(pos, fills), fills,
                                     final=bool(d.get("_closing"))):
                pend.insert(i, d)
        self._flush_outbox()

    PROVISIONAL_MAX_AGE_MS = 48 * 3600_000

    def _complete_provisional(self):
        """An exit recorded at full size from its order answer, because the
        history did not show all of that order's fills yet. Once every fill
        is visible the same row (same key) gets the real fee and fill time and
        is marked source 'fills'. Price and PnL stay as written, since tax and
        HealthMonitor counted them once; if the fills disagree with the answer
        price the row is left for the fill audit and an alert is sent."""
        prov = self.journal["provisional"]
        if not prov or DRY_RUN:
            return
        fills = self._query_fills(min(int(p["since_ms"]) for p in prov))
        if fills is None:
            return
        now = int(time.time() * 1000)
        changed = False
        for p in list(prov):
            want = {int(o): (float(v[0]), float(v[1])) for o, v in p["oids"].items()}
            dust = self._dust(p["asset"])
            mine = [f for f in fills if f.get("coin") == p["asset"]
                    and f.get("dir") == p["dir"] and f.get("oid") in want]
            done = all(sum(float(f["sz"]) for f in mine if f["oid"] == o) >= sz - dust
                       for o, (sz, _) in want.items())
            if not done:
                if now - int(p["created_ms"]) > self.PROVISIONAL_MAX_AGE_MS:
                    prov.remove(p)
                    changed = True
                    logger.warning(f"Record {p['key']}: fills still incomplete after 48 h; "
                                   f"left to the fill audit")
                continue
            prov.remove(p)
            changed = True
            agree = all(abs(_costs.vwap([(float(f["sz"]), float(f["px"])) for f in mine
                                         if f["oid"] == o]) - px) <= 1e-6 * max(1.0, abs(px))
                        for o, (_, px) in want.items())
            if not agree:
                self._alert(f"Record {p['key']}: fill prices differ from the order answer; "
                            f"left for the fill audit", "record_mismatch")
                continue
            trade = dict(p["trade"])
            trade["fees_usd"] = p["known_fee"] + sum(float(f.get("fee") or 0.0) for f in mine)
            trade["exit_time_ms"] = max([int(p["known_ms"])] + [int(f["time"]) for f in mine])
            trade["exit_price_source"] = "fills"
            notes = [n for n in (trade.get("notes") or "").split("; ")
                     if n and n != "fee=estimate"]
            trade["notes"] = "; ".join(notes) or None
            self.journal["outbox"].append({"key": p["key"], "trade": trade, "done": {}})
        if changed:
            self._save_state()
            self._flush_outbox()

    def _resolve_unresolved(self, pos: Position, late: list, final: bool = False,
                            fills: Optional[list] = None):
        """The fills of an exit recorded as unresolved have all turned up: write
        its trades row under the same key and close the unresolved record. Its
        size already left remaining_size_coin, so nothing else about the
        position changes and the fills are never counted in a later exit.
        `final`: it was the position's closing exit (the position is gone), so
        the row carries the entry fee and the loss reaches HealthMonitor once."""
        legs = [(float(f["sz"]), float(f["px"])) for f in late]
        size, vwap = sum(sz for sz, _ in legs), _costs.vwap(legs)
        key = pos.unresolved_key
        pnl = self._compute_pnl_usd(pos, vwap, size)
        oids = sorted({f["oid"] for f in late if f.get("oid") is not None})
        reason = pos.unresolved_reason or "exchange_close"
        if self._stop_oids(pos) & set(oids):
            reason = "sl_exchange"
        notes = [f"late fill of unresolved {key}"]
        entry_fee = 0.0
        if final:
            entry_fee, actual = self._entry_fee(pos, fills)
            if not actual:
                notes.append("entry_fee=estimate")
        trade = dict(
            asset=pos.asset,
            side=self._close_side(pos) if final else self._partial_close_side(pos),
            size_coin=size,
            size_usd=size * vwap, entry_price=pos.entry_price, exit_price=vwap,
            entry_time_ms=pos.entry_time_ms, exit_time_ms=max(int(f["time"]) for f in late),
            pnl_usd=pnl, pnl_pct=self._compute_pnl_pct(pos, vwap),
            fees_usd=sum(float(f.get("fee") or 0.0) for f in late) + entry_fee,
            exit_reason=reason, notes="; ".join(notes),
            strategy_type="unknown" if pos.origin == "orphan" else pos.strategy_type,
            leverage=pos.leverage, indicators_snapshot=pos.indicators_snapshot,
            run_mode="dry_run" if DRY_RUN else "live", cost=self._cost_columns(pos, None),
            record_key=key, exit_price_source="fills", exit_oids=oids)
        self.journal["outbox"].append({
            "key": key, "trade": trade, "resolve": {"record_key": key},
            "tax": {"event_type": "trade_close" if final else "trade_partial_close",
                    "asset": pos.asset, "amount_usd": size * vwap, "pnl_usd": pnl,
                    "notes": f"late fill of unresolved {key}"},
            "health": {"pnl_usd": pnl} if final else None,
            "done": {}})
        pos.seen_tids.extend(f.get("tid") for f in late)
        pos.seen_oids.extend(oids)
        pos.unresolved_key = pos.unresolved_until_ms = pos.unresolved_size = None
        pos.unresolved_reason = pos.unresolved_cloid = None
        pos.unresolved_oids = []
        self._save_state()
        self._alert(f"{pos.asset}: unresolved exit {key} resolved from its late fill "
                    f"({size} @ {vwap})", "exit_resolved")

    def _finish_position(self, pos: Position, item: Optional[dict], reason: Optional[str],
                         save: bool = True, closing_unresolved: bool = False):
        """Remove a position that is flat on the exchange. With item None its
        closing record was already written (a whole exit recorded before flat
        could be confirmed), so nothing new is recorded here."""
        self.positions.pop(pos.asset, None)
        self._retire_stop(pos, save=False)
        if pos.unresolved_key:
            # closing: the unresolved exit itself made the position flat, so its
            # row will be the closing record; otherwise a later exit was.
            self.journal["unresolved"].append({**pos.to_dict(), "_closing": closing_unresolved})
        if reason != "slippage_rollback":
            self.__dict__.setdefault("_cooldown_until", {})[pos.asset] = \
                time.time() + COOLDOWN_AFTER_CLOSE_MINUTES * 60
        if save:
            self._save_state()
            self._flush_outbox()
            self._cancel_stale_stops(pos.asset)

    def _flush_outbox(self):
        """Hand each saved exit record to every sink that has not taken it yet.
        Each sink is idempotent on the record key, so a crash between a write
        and the save that marks it done only repeats a no-op. A failing sink is
        retried on the next call and never blocks the others. Nothing here can
        send an order."""
        outbox = self.journal["outbox"]
        if not outbox:
            return
        from monitoring import trade_logger, tax_logger
        from monitoring.health import HealthMonitor
        sinks = (
            ("db", "trade", lambda it: trade_logger.log_trade(**it["trade"])),
            ("unresolved", "unresolved",
             lambda it: trade_logger.log_unresolved_exit(**it["unresolved"])),
            ("resolve", "resolve",
             lambda it: trade_logger.resolve_unresolved_exit(**it["resolve"])),
            ("tax", "tax", lambda it: tax_logger.log_taxable_event(record_key=it["key"],
                                                                     **it["tax"])),
            ("health", "health", lambda it: HealthMonitor().on_trade_close(
                it["health"]["pnl_usd"], INITIAL_CAPITAL_USD,
                key=it["health"].get("key", it["key"]))),
        )
        changed = False
        for item in list(outbox):
            done = item.setdefault("done", {})
            for sink, field_name, write in sinks:
                if done.get(sink) or not item.get(field_name):
                    continue
                try:
                    write(item)
                except Exception as e:
                    logger.error(f"Record {item['key']}: {sink} write failed ({e}); kept for retry")
                    if not item.get("alerted"):
                        item["alerted"] = True
                        changed = True
                        self._alert(f"Trade record {item['key']} not yet written to {sink}: "
                                    f"{e}. Kept for retry, no order affected.", "record_retry")
                    continue
                done[sink] = True
                changed = True
            if all(done.get(s) or not item.get(f) for s, f, _ in sinks):
                outbox.remove(item)
                changed = True
        if changed:
            try:
                self._save_state()
            except Exception as e:
                logger.error(f"State save after outbox flush failed: {e}")

    # ------------------------------------------------------------ exchange sync

    def sync_with_exchange(self) -> bool:
        """Once per management cycle (live only), from one positions read:
          * exits the bot has not recorded (hard SL fills between cycles or while
            the bot was down, lost order answers, crash recovery) are written
            from the fill history, once each,
          * entry intents with an unknown outcome are resolved,
          * positions the bot does not know (orphans) are adopted, and
          * a position without a hard stop gets one.
        Never sends an opening or closing order. Returns False (and changes
        nothing) when the exchange cannot be read."""
        if DRY_RUN:
            return True
        info = getattr(self, "info", None)
        if info is None:
            return False
        try:
            exch = self._exchange_positions(info.user_state(HYPERLIQUID_ACCOUNT))
        except Exception as e:
            logger.warning(f"Exchange sync skipped: positions unreadable ({e})")
            return False
        for asset, intent in list(self.journal["pending_entries"].items()):
            self._isolated(asset, self._resolve_pending_entry, intent, exch.get(asset))
        for asset, pos in list(self.positions.items()):
            self._isolated(asset, self._sync_position, pos, exch.get(asset))
        adopted = [a for a, p in exch.items()
                   if a not in self.positions and not self._intent_owns(a, p)
                   and self._isolated(a, self._adopt_orphan, a, p, "SYNC")]
        if adopted:
            self._alert(f"SYNC: adopted {len(adopted)} exchange orphan position(s): {adopted}",
                        "reconcile_orphan")
        self._cancel_stale_stops()
        self._complete_provisional()
        self._resolve_finished_unresolved()
        self._protect_unprotected()
        self._sweep_bot_stops()
        self._flush_outbox()
        return True

    def _sync_position(self, pos: Position, exch_pos: Optional[dict],
                       grace_ms: int = UNSETTLED_GRACE_MS):
        exch_size = 0.0
        if exch_pos is not None:
            szi = float(exch_pos["szi"])
            if (szi > 0) == pos.is_long:
                exch_size = abs(szi)
            else:
                logger.error(f"{pos.asset}: exchange holds the opposite direction; "
                             f"treating the managed position as closed")
        self.__dict__.setdefault("_exch_seen", {})[pos.position_id] = exch_size
        status = self._settle(pos, exch_size)
        if status == "none":
            if pos.pending_exit and self.positions.get(pos.asset) is pos:
                self._resolve_unsold_exit(pos)
        elif status == "partial":
            # Some of its fills are visible: the rest is lagging, not missing.
            self._handle_unsettled(pos, exch_size, "pending", max(grace_ms, UNSETTLED_GRACE_MS))
        elif status in ("pending", "unavailable"):
            self._handle_unsettled(pos, exch_size, status, grace_ms)

    def _resolve_unsold_exit(self, pos: Position):
        """The exchange shows nothing sold for a pending exit. Clear it only
        when that is certain, so the TP can be retried without over-selling."""
        pe = pos.pending_exit
        if pe.get("kind") == "full":
            clear = True        # reduce-only close of the whole size: a resend is safe
        else:
            clear = self._order_status(pe.get("cloid")) in ("absent", "terminal")
        if clear:
            logger.info(f"{pos.asset}: pending {pe.get('reason')} did not execute; cleared")
            pos.pending_exit = None
            self._save_state()

    def _handle_unsettled(self, pos: Position, exch_size: float, status: str,
                          grace_ms: int = UNSETTLED_GRACE_MS):
        """Size left the exchange but no fill explains it yet. Fills usually
        appear within seconds; after UNSETTLED_GRACE_MS with a readable history
        the gap is recorded as unresolved and alerted. No price is invented."""
        now = int(time.time() * 1000)
        if pos.unsettled_since_ms is None:
            pos.unsettled_since_ms = now
            self._save_state()
            if grace_ms > 0 or status == "unavailable":
                return
        if status == "unavailable":
            self._alert_throttled(f"fills:{pos.asset}", f"{pos.asset}: size left the exchange "
                                  f"but the fill history is unreadable; retrying",
                                  "fills_unavailable")
            return
        if now - pos.unsettled_since_ms < grace_ms:
            return
        self._settle(pos, exch_size, settle_now=True)

    def _make_unresolved(self, pos: Position, exch_size: float, ident: dict):
        """Record what left the exchange without (all of) its fills as ONE
        unresolved record, alerted, with no invented price. It keeps the
        identity of its order so that its fills, once visible, resolve it and
        are never counted in another exit."""
        now = int(time.time() * 1000)
        missing = pos.remaining_size_coin - exch_size
        reason = (pos.pending_exit or {}).get("reason") or "exchange_close"
        seq = (pos.pending_exit or {}).get("seq") or pos.exit_seq + 1
        key = f"{pos.position_id}:x{seq}"
        item = {"key": key, "done": {}, "unresolved": dict(
            record_key=key, asset=pos.asset, position_id=pos.position_id,
            side=self._close_side(pos), size_coin=missing, entry_price=pos.entry_price,
            entry_time_ms=pos.entry_time_ms, detected_at_ms=now, reason=reason,
            notes="exchange fills not (all) visible; exit price unknown")}
        self._alert(f"⚠️ {pos.asset}: {missing} left the exchange without all of its fills "
                    f"visible. Kept as an unresolved record (no price invented); the loss "
                    f"limits include it once its fills appear.", "exit_unresolved")
        pe = pos.pending_exit or {}
        if pe.get("kind") == "partial":     # the TP did sell: never sell it again
            pos.tp_hit_count = pe.get("tp_count", pos.tp_hit_count + 1)
            pos.tp_levels_remaining = pos.tp_levels_remaining[pe.get("tp_index", 0) + 1:]
            pos.be_stop_pending = bool(pe.get("be")) and exch_size > self._dust(pos.asset)
        pos.remaining_size_coin = exch_size
        pos.exit_seq = max(pos.exit_seq, seq)
        pos.pending_exit = None
        pos.unsettled_since_ms = None
        pos.unresolved_key, pos.unresolved_until_ms, pos.unresolved_size = key, now, missing
        pos.unresolved_reason = reason
        pos.unresolved_cloid, pos.unresolved_oids = ident.get("cloid"), list(ident.get("oids") or [])
        self.journal["outbox"].append(item)
        if exch_size <= self._dust(pos.asset):
            self._finish_position(pos, item, reason, save=False, closing_unresolved=True)
        self._save_state()
        self._flush_outbox()
        self._cancel_stale_stops(pos.asset)

    def _intent_owns(self, asset: str, p: dict) -> bool:
        """An exchange position in the direction of a pending entry intent is
        that intent's, resolved from the intent. One in the other direction is
        not ours and is adopted, so it is never left without a stop."""
        intent = self.journal["pending_entries"].get(asset)
        return intent is not None and (float(p["szi"]) > 0) == bool(intent["is_long"])

    def _adopt_orphan(self, asset: str, p: dict, tag: str) -> bool:
        """A position on the exchange the bot has no record of. Managed with
        the spot defaults (pct SL), marked origin='orphan' so its records say the
        strategy is unknown; leverage comes from the exchange and the entry time
        from the fills when they show it."""
        try:
            entry_price = float(p["entryPx"])
        except (KeyError, ValueError, TypeError):
            logger.warning(f"{tag}: skipping orphan {asset}: missing entryPx")
            return False
        size_coin = abs(float(p["szi"]))
        is_long = float(p["szi"]) > 0
        try:
            leverage = int((p.get("leverage") or {}).get("value") or 1)
        except (TypeError, ValueError, AttributeError):
            leverage = 1
        now = int(time.time() * 1000)
        entry_ms = now
        fills = self._query_fills(now - ORPHAN_FILL_LOOKBACK_MS)
        for cyc in _fills.reconstruct_positions(fills or []):
            if cyc["coin"] == asset and cyc["close_time_ms"] is None \
                    and cyc["is_long"] == is_long and not cyc["truncated"]:
                entry_ms = cyc["open_time_ms"]
        sl_price = entry_price * (1 + SPOT["cutloss_pct"] / 100) if is_long \
            else entry_price * (1 - SPOT["cutloss_pct"] / 100)
        self.positions[asset] = Position(
            asset=asset,
            entry_price=entry_price,
            entry_size_coin=size_coin,
            remaining_size_coin=size_coin,
            entry_size_usd=size_coin * entry_price,
            entry_time_ms=entry_ms,
            tp_levels_remaining=_normalize_tp_levels(SPOT["take_profits"]),
            initial_sl_price=sl_price,
            current_sl_price=sl_price,
            strategy_type="spot",
            leverage=leverage,
            is_long=is_long,
            sl_mode="pct",
            origin="orphan",
        )
        logger.warning(
            f"{tag}: adopted orphan {asset}: {size_coin} @ "
            f"${entry_price:.4f}, SL target=${sl_price:.4f}"
            + ("" if entry_ms != now else " (entry time unknown: no opening fill found)")
        )
        self._save_state()
        return True

    def _protect_unprotected(self):
        """Give every live position without a hard stop one (checking first for
        a stop already resting), at most once per SL_RETRY_INTERVAL_SEC each."""
        retry_at = self.__dict__.setdefault("_sl_retry_at", {})
        now = time.time()
        if any(p.sl_oid is not None for p in self.positions.values()):
            live = self._live_trigger_oids()     # None: unreadable, change nothing
            for a, p in self.positions.items():
                if live is not None and p.sl_oid is not None and p.sl_oid not in live:
                    logger.error(f"{a}: hard stop {p.sl_oid} is no longer resting; replacing")
                    self._alert(f"{a}: hard stop {p.sl_oid} vanished from the exchange; "
                                f"placing a new one", "sl_missing")
                    p.past_sl_oids.append(int(p.sl_oid))   # it may have filled
                    p.sl_oid = None
                    retry_at.pop(a, None)
        due = [a for a, p in self.positions.items()
               if p.sl_oid is None and p.current_sl_price > 0 and not p.pending_exit
               and self._stop_size(p) > self._dust(a) and now >= retry_at.get(a, 0)]
        if not due:
            return
        for a in due:
            retry_at[a] = now + SL_RETRY_INTERVAL_SEC
        self._sync_stop_losses(due, "SL PROTECT")

    def _cost_columns(self, pos: Position, exit_cost: Optional[dict]) -> dict:
        cost = dict(pos.entry_cost or {})
        cost.update(exit_cost or {})
        return cost
    def get_open_positions_value_usd(self, current_prices: dict[str, float]) -> float:
        total = 0
        for asset, pos in self.positions.items():
            price = current_prices.get(asset, pos.entry_price)
            total += pos.remaining_size_coin * price
        return total
