"""Chronological replay of the CURRENT spot strategy over recorded data.

Entry decisions call the production gate directly
(strategy.spot_strategy.evaluate_entry — extracted verbatim from scan()).
Stage-1 ctx pre-filtering, candidate capping, slot/capacity gating, cooldowns
and exit mechanics mirror the live pipeline as diagnosed in the STAGE-1 audit
of spot_strategy.py / main.py / allocation_manager.py / order_manager.py.

Documented approximations (5m-candle granularity vs the live 60s loop):
  * Scan ticks are aligned to the 5m lattice; live cycles are phase-shifted
    by bot start time. Validation therefore matches entries within +/-2 candles.
  * Exits run on the candle path. When a bar touches both an adverse level
    (SL/breakeven) and a favorable one (TP), the ADVERSE level is assumed to
    fill first (conservative intrabar ambiguity rule).
  * SL/TP fills execute exactly at their trigger prices; live fills happen at
    the first 60s mid at/past the level (typically slightly beyond it).
  * Max-hold/PSAR is evaluated once per bar (at bar start) instead of every
    60s; the PSAR window is the ~101 bars ending at the current bar, mirroring
    the live 100-bar fetch.
  * Sizing equity is cash + open notional at entry price; live uses account
    value (marks). Lot-size rounding (szDecimals) is unknown offline and
    skipped.
No network calls. No config values are modified — everything is imported.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd

from config import (
    SPOT, TAKER_FEE_RATE,
    MAX_OPEN_POSITIONS, MAX_OPEN_POSITIONS_PER_STRATEGY, STRATEGY_POOL_SPLIT,
    MAX_POSITION_SIZE_USD, SPOT_MIN_POSITION_FLOOR,
    MAX_CANDIDATES_PER_CYCLE, SCAN_MIN_24H_VOLUME_USD,
    MAX_ACCEPTABLE_FUNDING_RATE_HOURLY, NEVER_TRADE_FUNDING_WINDOW_MINUTES,
    COOLDOWN_AFTER_CLOSE_MINUTES,
    PSAR_STEP, PSAR_MAX_STEP, PSAR_HOLD_MAX_HOURS,
)
from strategy.indicators import compute_psar
from strategy.spot_strategy import evaluate_entry, MIN_BARS_NEEDED

from backtest.data import BAR_MS, ms_to_iso

LOOKBACK_MS = SPOT["candle_lookback"] * BAR_MS          # live fetch window
PSAR_WINDOW_MS = 100 * BAR_MS                            # live PSAR fetch window
SIGNALS_PER_CYCLE_CAP = 3                                # scan(): `if len(signals) >= 3: break`
SNAPSHOT_MAX_AGE_MS = 600_000                            # >10min since last ctx = GAP
COOLDOWN_MS = COOLDOWN_AFTER_CLOSE_MINUTES * 60_000
MAX_HOLD_MS = int(SPOT["max_hold_hours"] * 3_600_000)
PSAR_CEILING_MS = int(PSAR_HOLD_MAX_HOURS * 3_600_000)

# SPOT exit geometry (config, current deployment)
CUTLOSS_FRAC = SPOT["cutloss_pct"] / 100.0               # -0.01
TP_LEVELS = [(float(p), float(f), a) for p, f, a in SPOT["take_profits"]]
TP1_PCT, TP1_FRAC, TP1_ACTION = TP_LEVELS[0]             # (1.75, 0.50, 'breakeven')
TP2_PCT, TP2_FRAC, _ = TP_LEVELS[1]                      # (2.75, 1.00, None)


def simulate_bar_exits(
    entry_px: float, sl_px: float, tp_state: int,
    o: float, h: float, l: float, c: float,
) -> list[tuple[str, float, float]]:
    """Intrabar exit simulation for one 5m candle of a long spot position.

    tp_state: 0 = TP1 still pending (SL at initial -1%), 1 = TP1 done (SL at
    breakeven = entry). Returns ordered events (kind, fill_px, frac_of_remaining)
    with kind in {'sl','be_stop','tp1','tp2'}; a full-close kind ends the
    position. AMBIGUITY RULE: whenever the bar touches both the active
    stop and a TP level, the ADVERSE level fills first (conservative).
    """
    tp1_px = entry_px * (1 + TP1_PCT / 100)
    tp2_px = entry_px * (1 + TP2_PCT / 100)

    if tp_state == 0:
        if l <= sl_px:                     # touches stop (adverse-first even if TP touched)
            return [("sl", sl_px, 1.0)]
        events = []
        if h >= tp1_px:
            events.append(("tp1", tp1_px, TP1_FRAC))
            # SL is now breakeven; stay adverse-first for the rest of the bar.
            if l <= entry_px:
                events.append(("be_stop", entry_px, 1.0))
            elif h >= tp2_px:
                events.append(("tp2", tp2_px, TP2_FRAC))
        return events

    # tp_state == 1: SL already at breakeven
    if l <= sl_px:
        return [("be_stop", sl_px, 1.0)]
    if h >= tp2_px:
        return [("tp2", tp2_px, TP2_FRAC)]
    return []


@dataclass
class SimPosition:
    asset: str
    entry_ts: int
    entry_px: float
    size_usd: float
    size_coin: float
    remaining_coin: float
    sl_px: float
    tp_state: int = 0                 # 0 = TP1 pending, 1 = TP1 done (breakeven)
    fees_usd: float = 0.0
    pnl_gross_usd: float = 0.0
    legs: list = field(default_factory=list)


class SpotReplay:
    def __init__(
        self,
        candles: dict[str, pd.DataFrame],
        snapshots: list[dict],
        start_ms: int,
        end_ms: int,
        initial_capital: float,
        entry_filter=None,
        gate_cache: Optional[dict] = None,
        psar_cache: Optional[dict] = None,
    ):
        """entry_filter: optional stage-2 hypothesis hook, called as
        entry_filter(now_ms, asset) -> bool (True = allow) for every signal
        that PASSED the entry gate, before it joins the per-cycle signal list.
        It vetoes entries without touching the gate itself; a rejected signal
        frees its slot in the 3-signal cap for the next candidate (where a
        live contextual gate would sit). None = stage-1 baseline behavior.

        gate_cache / psar_cache: optional dicts shared across replays to
        memoize evaluate_entry verdicts keyed (asset, tick) and PSAR
        favors-hold results — both are deterministic and independent of
        position/filter state, so sharing them across a grid of filter runs
        changes nothing but runtime."""
        self._candles = candles
        self._t_index = {a: df.index.values for a, df in candles.items()}
        self._snapshots = snapshots
        self._snap_ts = np.array([s["ts"] for s in snapshots], dtype=np.int64)
        self.start_ms = int(start_ms)
        self.end_ms = int(end_ms)
        self.cash = float(initial_capital)
        self.entry_filter = entry_filter
        self._gate_cache = gate_cache
        self._psar_cache = psar_cache

        self.positions: dict[str, SimPosition] = {}
        self.cooldown_until: dict[str, int] = {}
        self.closed: list[dict] = []
        self.tick_states: dict[int, dict] = {}
        self.diag = {
            "ticks": 0, "gap_ticks": 0, "slots_full_ticks": 0,
            "funding_window_blocked_ticks": 0, "signals": 0,
            "gate_passes": 0, "rejected_by_filter": 0,
            "entries": 0, "rejected_cooldown": 0, "rejected_size": 0,
        }

    # ------------------------------------------------------------- data access

    def _latest_snapshot(self, now_ms: int) -> Optional[dict]:
        i = int(np.searchsorted(self._snap_ts, now_ms, side="right")) - 1
        if i < 0:
            return None
        snap = self._snapshots[i]
        if now_ms - snap["ts"] > SNAPSHOT_MAX_AGE_MS:
            return None    # ctx GAP: the live bot was not refreshing here
        return snap

    def _bar_at(self, asset: str, t: int):
        arr = self._t_index.get(asset)
        if arr is None:
            return None
        i = int(np.searchsorted(arr, t))
        if i >= len(arr) or arr[i] != t:
            return None
        return self._candles[asset].iloc[i]

    def _scan_df(self, asset: str, now_ms: int) -> Optional[pd.DataFrame]:
        """Rebuild the candle frame scan() would fetch at `now`: the last
        `candle_lookback` CLOSED bars (t >= now - lookback, t + 300s <= now)
        plus a stub in-progress row at t=now (its content never influences
        evaluate_entry — every window excludes iloc[-1])."""
        arr = self._t_index.get(asset)
        if arr is None:
            return None
        lo = int(np.searchsorted(arr, now_ms - LOOKBACK_MS, side="left"))
        hi = int(np.searchsorted(arr, now_ms - BAR_MS, side="right"))
        closed = self._candles[asset].iloc[lo:hi]
        if len(closed) + 1 < 50:          # mirrors live `len(candles) < 50`
            return None
        last_close = float(closed["close"].iloc[-1])
        stub = pd.DataFrame(
            {"open": last_close, "high": last_close, "low": last_close,
             "close": last_close, "volume": 0.0},
            index=pd.Index([now_ms], name=closed.index.name),
        )
        return pd.concat([closed, stub])

    def _psar_favors_hold(self, asset: str, now_ms: int) -> bool:
        """Mirror OrderManager._psar_favors_hold at detection time `now`
        (inside the in-progress bar): PSAR over the ~101 bars ending at the
        current bar, compared on the last CLOSED bar (iloc[-2]). PSAR is
        causal, so including the current bar's row cannot leak its outcome
        into the -2 comparison. Unavailable/short data -> False (allow close),
        like live."""
        if self._psar_cache is not None and (asset, now_ms) in self._psar_cache:
            return self._psar_cache[(asset, now_ms)]
        result = self._psar_favors_hold_uncached(asset, now_ms)
        if self._psar_cache is not None:
            self._psar_cache[(asset, now_ms)] = result
        return result

    def _psar_favors_hold_uncached(self, asset: str, now_ms: int) -> bool:
        arr = self._t_index.get(asset)
        if arr is None:
            return False
        lo = int(np.searchsorted(arr, now_ms - PSAR_WINDOW_MS, side="left"))
        hi = int(np.searchsorted(arr, now_ms, side="right"))
        df = self._candles[asset].iloc[lo:hi][["high", "low", "close"]]
        if len(df) < 10:
            return False
        df = df.reset_index(drop=True)
        try:
            sar = compute_psar(df, step=PSAR_STEP, max_step=PSAR_MAX_STEP)
            return float(sar.iloc[-2]) < float(df["close"].iloc[-2])
        except Exception:
            return False

    def _gate_verdict(self, asset: str, now_ms: int) -> Optional[tuple[bool, float]]:
        """Cached entry-gate verdict for (asset, tick): (passed, entry_px), or
        None when candle data is insufficient. Deterministic in (asset, tick) —
        independent of positions and filters — hence safely memoizable across
        replays."""
        key = (asset, now_ms)
        if self._gate_cache is not None and key in self._gate_cache:
            return self._gate_cache[key]
        df = self._scan_df(asset, now_ms)
        if df is None or len(df) < MIN_BARS_NEEDED:
            verdict = None
        else:
            passed, details = evaluate_entry(df)
            verdict = (passed, details["close"])
        if self._gate_cache is not None:
            self._gate_cache[key] = verdict
        return verdict

    # ----------------------------------------------------------------- sizing

    def _equity(self) -> float:
        return self.cash + sum(
            p.remaining_coin * p.entry_px for p in self.positions.values()
        )

    def _position_size(self) -> float:
        """Mirror AllocationManager.calculate_position_size for spot:
        equal slots (1/5 of the spot pool), capped by remaining pool capacity,
        exchange-min floor, MAX_POSITION_SIZE ceiling."""
        equity = self._equity()
        pool_total = equity * STRATEGY_POOL_SPLIT["spot"]
        pool_used = sum(
            p.remaining_coin * p.entry_px for p in self.positions.values()
        )
        capacity = pool_total - pool_used
        min_size = float(SPOT_MIN_POSITION_FLOOR)
        if capacity < min_size:
            return 0.0
        allocation = sorted(SPOT["allocation_split"], reverse=True)
        existing = len(self.positions)
        if existing >= len(allocation):
            return 0.0
        size = pool_total * allocation[existing]
        if size < min_size:
            size = min_size
        if size > MAX_POSITION_SIZE_USD:
            size = float(MAX_POSITION_SIZE_USD)
        if size > capacity:
            size = max(min_size, capacity)
        return size

    # ------------------------------------------------------------------ stage 1

    @staticmethod
    def _funding_window_blocked(now_ms: int) -> bool:
        """scan()'s wall-clock funding-window gate (UTC minute-of-hour)."""
        mins = (now_ms // 60_000) % 60
        to_next = 60 - mins
        w = NEVER_TRADE_FUNDING_WINDOW_MINUTES
        return to_next < w or mins < w

    def _stage1_candidates(self, now_ms: int, snap: dict) -> list[tuple[str, float]]:
        """Ctx-only pre-filter, mirroring scan() stage 1: skip held assets,
        funding gates, valid markPx/prevDayPx, 24h volume floor; sort by
        dayNtlVlm DESC; cap at MAX_CANDIDATES_PER_CYCLE."""
        if self._funding_window_blocked(now_ms):
            return []
        candidates: list[tuple[str, float]] = []
        for asset, ctx in snap["assets"].items():
            if asset in self.positions:
                continue
            try:
                funding = float(ctx.get("funding", 0) or 0)
            except (TypeError, ValueError):
                funding = 0.0
            if abs(funding) > MAX_ACCEPTABLE_FUNDING_RATE_HOURLY:
                continue
            try:
                mark = float(ctx.get("markPx", 0) or 0)
                prev = float(ctx.get("prevDayPx", 0) or 0)
                day_vol = float(ctx.get("dayNtlVlm", 0) or 0)
            except (TypeError, ValueError):
                continue
            if mark <= 0 or prev <= 0:
                continue
            if day_vol < SCAN_MIN_24H_VOLUME_USD:
                continue
            candidates.append((asset, day_vol))
        candidates.sort(key=lambda t: t[1], reverse=True)
        return candidates[:MAX_CANDIDATES_PER_CYCLE]

    # ------------------------------------------------------------------- scan

    def _scan_and_enter(self, now_ms: int):
        state = {"open": tuple(self.positions), "gap": False, "scanned": False,
                 "cooldown": tuple(a for a, t in self.cooldown_until.items()
                                   if now_ms < t)}
        self.tick_states[now_ms] = state

        # main.py only launches a spot scan when a spot slot is free
        if len(self.positions) >= MAX_OPEN_POSITIONS_PER_STRATEGY["spot"]:
            self.diag["slots_full_ticks"] += 1
            return
        snap = self._latest_snapshot(now_ms)
        if snap is None:
            state["gap"] = True
            self.diag["gap_ticks"] += 1
            return
        state["scanned"] = True
        if self._funding_window_blocked(now_ms):
            self.diag["funding_window_blocked_ticks"] += 1

        signals = []
        for asset, _day_vol in self._stage1_candidates(now_ms, snap):
            verdict = self._gate_verdict(asset, now_ms)
            if verdict is None:
                continue
            passed, gate_entry_px = verdict
            if not passed:
                continue
            self.diag["gate_passes"] += 1
            if self.entry_filter is not None and not self.entry_filter(now_ms, asset):
                self.diag["rejected_by_filter"] += 1
                continue
            signals.append((asset, gate_entry_px))
            if len(signals) >= SIGNALS_PER_CYCLE_CAP:
                break
        self.diag["signals"] += len(signals)

        for asset, entry_px in signals:   # entry_px = latest closed close
            if len(self.positions) >= MAX_OPEN_POSITIONS:
                break
            size_usd = self._position_size()
            if size_usd <= 0:
                self.diag["rejected_size"] += 1
                continue
            if now_ms < self.cooldown_until.get(asset, 0):
                self.diag["rejected_cooldown"] += 1
                continue
            size_coin = size_usd / entry_px
            fee = size_usd * TAKER_FEE_RATE
            self.cash -= size_usd + fee
            self.positions[asset] = SimPosition(
                asset=asset, entry_ts=now_ms, entry_px=entry_px,
                size_usd=size_usd, size_coin=size_coin,
                remaining_coin=size_coin,
                sl_px=entry_px * (1 + CUTLOSS_FRAC),
                fees_usd=fee,
            )
            self.diag["entries"] += 1

    # ------------------------------------------------------------------ manage

    def _sell(self, pos: SimPosition, kind: str, px: float, frac: float, ts: int):
        size = pos.remaining_coin * frac
        proceeds = size * px
        fee = proceeds * TAKER_FEE_RATE
        self.cash += proceeds - fee
        pos.fees_usd += fee
        pos.pnl_gross_usd += (px - pos.entry_px) * size
        pos.remaining_coin -= size
        pos.legs.append({"kind": kind, "ts": ts, "px": px, "size_coin": size,
                         "fee_usd": fee})

    def _close_full(self, pos: SimPosition, reason: str, px: float, ts: int):
        self._sell(pos, reason, px, 1.0, ts)
        self.closed.append({
            "asset": pos.asset,
            "entry_ts": pos.entry_ts,
            "entry_iso": ms_to_iso(pos.entry_ts),
            "entry_px": pos.entry_px,
            "size_usd": pos.size_usd,
            "exit_ts": ts,
            "exit_iso": ms_to_iso(ts),
            "exit_px": px,
            "exit_reason": reason,
            "pnl_gross_usd": pos.pnl_gross_usd,
            "fees_usd": pos.fees_usd,
            "pnl_net_usd": pos.pnl_gross_usd - pos.fees_usd,
            "n_legs": len(pos.legs),
            "legs": list(pos.legs),
        })
        del self.positions[pos.asset]
        self.cooldown_until[pos.asset] = ts + COOLDOWN_MS

    def _manage(self, now_ms: int):
        """Process the bar that just closed ([now-5m, now)) for every open
        position — order of checks mirrors manage_open_positions():
        max-hold/PSAR first, then the SL/TP candle path."""
        bar_t = now_ms - BAR_MS
        for asset in list(self.positions):
            pos = self.positions[asset]
            bar = self._bar_at(asset, bar_t)
            if bar is None:
                continue    # no data for this bar (live would just see no mid)

            held_ms = bar_t - pos.entry_ts
            if held_ms >= MAX_HOLD_MS:
                favors = self._psar_favors_hold(asset, bar_t)
                if not (favors and held_ms < PSAR_CEILING_MS):
                    reason = "max_hold_ceiling" if favors else "max_hold_psar_flip"
                    self._close_full(pos, reason, float(bar["open"]), bar_t)
                    continue
                # PSAR favors hold -> fall through to SL/TP checks (live parity)

            events = simulate_bar_exits(
                pos.entry_px, pos.sl_px, pos.tp_state,
                float(bar["open"]), float(bar["high"]),
                float(bar["low"]), float(bar["close"]),
            )
            for kind, px, frac in events:
                if kind == "tp1":
                    self._sell(pos, "tp1", px, frac, now_ms)
                    pos.sl_px = pos.entry_px       # post_action 'breakeven'
                    pos.tp_state = 1
                else:
                    self._close_full(pos, kind, px, now_ms)
                    break

    # -------------------------------------------------------------------- run

    def run(self) -> pd.DataFrame:
        """Replay: scan cadence 300s on closed candles; manage exits on every
        bar until candle data ends (positions entered before end_ms may exit
        after it). Still-open positions at data end are force-closed with
        exit_reason='eod_forced' (excluded from exit-mix validation)."""
        data_end = max(int(arr[-1]) for arr in self._t_index.values() if len(arr))
        now = self.start_ms
        while now <= data_end + BAR_MS:
            self._manage(now)
            if now <= self.end_ms:
                self.diag["ticks"] += 1
                self._scan_and_enter(now)
            if not self.positions and now > self.end_ms:
                break
            now += BAR_MS

        for asset in list(self.positions):
            pos = self.positions[asset]
            arr = self._t_index[asset]
            i = int(np.searchsorted(arr, data_end, side="right")) - 1
            last_bar = self._candles[asset].iloc[i]
            self._close_full(
                pos, "eod_forced", float(last_bar["close"]), int(arr[i]) + BAR_MS
            )

        return pd.DataFrame(self.closed)

    # ------------------------------------------------------------- diagnostics

    def explain(self, asset: str, now_ms: int) -> dict:
        """Why did/didn't `asset` produce an entry at scan tick `now_ms`?
        Reconstructs stage 1 + stage 2 using the tick state recorded during
        run() (open slots, cooldowns). For missed-entry forensics only."""
        out: dict = {"asset": asset, "tick": now_ms, "tick_iso": ms_to_iso(now_ms)}
        state = self.tick_states.get(now_ms)
        if state is None:
            out["cause"] = "tick_not_scanned (outside window or slots full at launch)"
            return out
        if state["gap"]:
            out["cause"] = "ctx_gap (no fresh snapshot <=10min)"
            return out
        if len(state["open"]) >= MAX_OPEN_POSITIONS_PER_STRATEGY["spot"]:
            out["cause"] = f"slots_full (open={list(state['open'])})"
            return out
        if asset in state["open"]:
            out["cause"] = "already_held"
            return out
        if asset in state["cooldown"]:
            out["cause"] = "cooldown"
            return out
        if self._funding_window_blocked(now_ms):
            out["cause"] = "funding_window (minute-of-hour gate)"
            return out

        snap = self._latest_snapshot(now_ms)
        ctx = snap["assets"].get(asset) if snap else None
        if ctx is None:
            out["cause"] = "asset_not_in_ctx_snapshot"
            return out
        try:
            day_vol = float(ctx.get("dayNtlVlm", 0) or 0)
        except (TypeError, ValueError):
            day_vol = 0.0
        out["day_ntl_vlm"] = day_vol
        if day_vol < SCAN_MIN_24H_VOLUME_USD:
            out["cause"] = f"volume_below_500k (${day_vol:,.0f})"
            return out
        funding = float(ctx.get("funding", 0) or 0)
        if abs(funding) > MAX_ACCEPTABLE_FUNDING_RATE_HOURLY:
            out["cause"] = f"funding_rate ({funding})"
            return out

        # Rank among this tick's candidates (recomputed with recorded state)
        saved_positions = self.positions
        self.positions = {a: None for a in state["open"]}   # only keys matter
        try:
            cands = self._stage1_candidates(now_ms, snap)
        finally:
            self.positions = saved_positions
        names = [a for a, _ in cands]
        if asset not in names:
            out["cause"] = f"not_in_top{MAX_CANDIDATES_PER_CYCLE}_by_volume"
            return out
        out["candidate_rank"] = names.index(asset) + 1

        df = self._scan_df(asset, now_ms)
        if df is None or len(df) < MIN_BARS_NEEDED:
            out["cause"] = "insufficient_candle_data"
            return out
        passed, details = evaluate_entry(df)
        out["gate_passed"] = passed
        out["conds"] = details["conds"]
        if passed:
            out["cause"] = ("gate_passed_but_signal_cap_or_entry_rejected "
                            "(3-signal cap / sizing / cooldown at execution)")
        else:
            failed = [k for k, v in details["conds"].items() if not v]
            out["cause"] = "gate_failed: " + ",".join(failed)
        return out
