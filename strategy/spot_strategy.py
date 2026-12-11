"""
SpotStrategy — spot long-only di Hyperliquid Perp leverage 1x.

ARCHITECTURE (rate-limit safe):
  Stage 1 — ctx-only pre-filter (0 API call per asset):
    funding window + dayNtlVlm + drop = markPx/prevDayPx-1
  Stage 2 — top-N survivors only:
    sort by day_vol DESC → cap at MAX_CANDIDATES_PER_CYCLE
    fetch 5m candles → indicators → signals

Sebelum refactor, pipeline lama melakukan ~365 API calls/cycle dan kena HTTP 429.
Sekarang ≤21 calls/cycle (1 universe meta + ≤20 candles).
"""
import time
from typing import Optional
import pandas as pd
from loguru import logger
from hyperliquid.info import Info

from config import (
    SPOT, get_api_url, SCAN_MIN_24H_VOLUME_USD,
    MAX_ACCEPTABLE_FUNDING_RATE_HOURLY, NEVER_TRADE_FUNDING_WINDOW_MINUTES,
    MAX_CANDIDATES_PER_CYCLE, CANDLE_FETCH_INTER_CALL_SLEEP_SEC,
)
from strategy.base_strategy import BaseStrategy, TradeSignal
from strategy.indicators import (
    compute_stoch_rsi, compute_macd, compute_ema,
    compute_drop_pct, is_green_candle,
    is_macd_turning_from_negative, has_concentrated_volume_burst,
)
from strategy.universe import UniverseFetcher


TIMEFRAME_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000,
}

# Widest window the entry conditions look back over (+2 for the closed-candle
# contract: latest closed is iloc[-2], live candle iloc[-1] excluded).
MIN_BARS_NEEDED = max(
    SPOT["drop_lookback_candles"], SPOT["volume_lookback_candles"]
) + 2


def evaluate_entry(df: pd.DataFrame) -> tuple[bool, dict]:
    """Pure spot entry gate — the exact Stage-2 pipeline scan() applies.

    `df` is a raw 5m OHLCV DataFrame shaped like _fetch_5m_candles() output:
    indexed by candle open time (ms), columns open/high/low/close/volume, with
    the IN-PROGRESS candle at iloc[-1] and the latest CLOSED candle at
    iloc[-2]. Every window below excludes iloc[-1], and all indicators are
    causal, so the content of the last row never influences the verdict —
    offline callers may pass a stub row there.

    Returns (passed, details). `details["conds"]` holds the six named booleans
    (below_ema60, ema_fast_below_slow, green, stoch_xover, macd_turn,
    vol_burst); the remaining keys are the latest-closed-candle values scan()
    logs and snapshots. The input df is NOT mutated.
    """
    if len(df) < MIN_BARS_NEEDED:
        return False, {
            "conds": {
                "below_ema60": False, "ema_fast_below_slow": False,
                "green": False, "stoch_xover": False,
                "macd_turn": False, "vol_burst": False,
            },
            "insufficient_data": True,
        }

    # Compute indicators so df has stoch_rsi_k/d, macd_hist. The new
    # helpers read stoch_k/stoch_d, so alias them after compute_stoch_rsi.
    df = df.copy()
    df = compute_stoch_rsi(
        df,
        length=SPOT["stoch_rsi_length"],
        k_smooth=SPOT["stoch_rsi_k_smooth"],
        d_smooth=SPOT["stoch_rsi_d_smooth"],
        oversold=SPOT["stoch_rsi_oversold"],
    )
    df["stoch_k"] = df["stoch_rsi_k"]
    df["stoch_d"] = df["stoch_rsi_d"]
    df = compute_macd(
        df,
        fast=SPOT["macd_fast"],
        slow=SPOT["macd_slow"],
        signal=SPOT["macd_signal"],
    )
    df = compute_ema(
        df,
        fast=SPOT["ema_fast_period"],
        slow=SPOT["ema_slow_period"],
    )

    # Entry conditions (all on the latest closed candle / windows).
    drop_pct = compute_drop_pct(df, lookback=SPOT["drop_lookback_candles"])
    close_last = float(df["close"].iloc[-2])
    ema_fast_last = float(df["ema_fast"].iloc[-2])
    ema_slow_last = float(df["ema_slow"].iloc[-2])
    cond_below_ema = close_last < ema_slow_last
    cond_ema_cross = ema_fast_last < ema_slow_last
    cond_green = is_green_candle(df)
    # Stoch-RSI golden cross within the last `stoch_cross_lookback` (=2)
    # CLOSED candles, not just the single last-closed bar. Reuse the SAME
    # `stoch_golden_cross` column + windowed .any() as the pure
    # evaluate_spot_conditions() helper so inline and helper agree. The
    # oversold constraint (config oversold=20) is already baked into the
    # column by compute_stoch_golden_cross().
    # INDEXING: the live (unclosed) candle is index -1 and is EXCLUDED by
    # the `:-1` upper bound. For lb=2 the window is values[-3:-1] = the
    # last two CLOSED candles (-3, -2); the cross may occur at the
    # last-closed bar (-2) or the one before it (-3).
    lb = SPOT["stoch_cross_lookback"]
    gc_window = df["stoch_golden_cross"].values[-(lb + 1):-1]
    cond_stoch = bool(gc_window.any())
    cond_macd = is_macd_turning_from_negative(df)
    cond_vol = has_concentrated_volume_burst(
        df,
        lookback=SPOT["volume_lookback_candles"],
        multiplier=SPOT["volume_burst_multiplier"],
        min_bars=SPOT["volume_burst_min_bars"],
        max_bars=SPOT["volume_burst_max_bars"],
    )

    conds = {
        "below_ema60": cond_below_ema,
        "ema_fast_below_slow": cond_ema_cross,
        "green": cond_green,
        "stoch_xover": cond_stoch,
        "macd_turn": cond_macd,
        "vol_burst": cond_vol,
    }

    latest = df.iloc[-2]   # latest CLOSED candle (never iloc[-1])
    avg_prev = df["volume"].iloc[-5:-2].mean()
    vol_ratio = float(latest["volume"] / avg_prev) if avg_prev > 0 else 0.0
    details = {
        "conds": conds,
        "close": close_last,
        "ema_fast": ema_fast_last,
        "ema_slow": ema_slow_last,
        "stoch_k": float(latest["stoch_rsi_k"]),
        "stoch_d": float(latest["stoch_rsi_d"]),
        "macd_hist": float(latest["macd_hist"]),
        "drop_pct": drop_pct,
        "vol_ratio": vol_ratio,
        "ts_ms": int(latest.name),
    }
    return all(conds.values()), details


class SpotStrategy(BaseStrategy):
    strategy_type = "spot"

    def __init__(self, info: Info = None, universe: UniverseFetcher = None,
                 order_manager=None):
        self._info = info or Info(get_api_url(), skip_ws=True)
        self._universe = universe or UniverseFetcher(self._info)
        # Used for the anti-duplicate gate in scan(): assets already held are
        # skipped before any candle fetch (saves API calls too).
        self._order_manager = order_manager
        self._candles_cache: dict[str, tuple] = {}        # asset → (df, ts)

    # =========================================================== STAGE 1
    # Ctx-only pre-filter. Tidak ada API call per asset di stage ini.

    def _passes_funding(self, ctx: dict) -> bool:
        try:
            funding = float(ctx.get("funding", 0) or 0)
            if abs(funding) > MAX_ACCEPTABLE_FUNDING_RATE_HOURLY:
                return False
            now_utc = time.gmtime()
            mins = now_utc.tm_min
            to_next = 60 - mins
            if to_next < NEVER_TRADE_FUNDING_WINDOW_MINUTES or mins < NEVER_TRADE_FUNDING_WINDOW_MINUTES:
                return False
            return True
        except (KeyError, ValueError, TypeError):
            return True

    def _passes_volume(self, asset: str, ctx: dict) -> bool:
        # Spec gate: "24h volume > $500,000". dayNtlVlm is the 24h notional
        # volume from meta_and_asset_ctxs (0 API call per asset).
        try:
            vol = float(ctx.get("dayNtlVlm", 0) or 0)
            return vol >= SCAN_MIN_24H_VOLUME_USD
        except (ValueError, TypeError):
            return False

    def _ctx_metrics(self, ctx: dict) -> Optional[tuple[float, float, float]]:
        """Extract (mark_px, day_vol_usd, drop_pct) dari ctx. None jika data tidak valid."""
        try:
            mark = float(ctx.get("markPx", 0) or 0)
            prev = float(ctx.get("prevDayPx", 0) or 0)
            day_vol = float(ctx.get("dayNtlVlm", 0) or 0)
        except (TypeError, ValueError):
            return None
        if mark <= 0 or prev <= 0:
            return None
        drop_pct = (mark / prev - 1) * 100
        return mark, day_vol, drop_pct

    # =========================================================== STAGE 2
    # 5m candle fetch (hanya untuk top-N survivors).

    def _fetch_5m_candles(self, asset: str) -> Optional[pd.DataFrame]:
        now = time.time()
        cached = self._candles_cache.get(asset)
        if cached and (now - cached[1]) < 30:
            return cached[0]

        tf = SPOT["timeframe"]
        lookback = SPOT["candle_lookback"]
        end_ms = int(now * 1000)
        start_ms = end_ms - lookback * TIMEFRAME_MS[tf]
        try:
            candles = self._info.candles_snapshot(asset, tf, start_ms, end_ms)
        except Exception as e:
            msg = str(e).lower()
            if "429" in msg or "rate limit" in msg:
                logger.warning(f"{asset}: rate-limited on 5m fetch, will retry next cycle")
            else:
                logger.debug(f"{asset}: 5m fetch error: {e}")
            return None
        if not candles or len(candles) < 50:
            return None
        df = pd.DataFrame([
            {"time": int(c["t"]), "open": float(c["o"]), "high": float(c["h"]),
             "low": float(c["l"]), "close": float(c["c"]), "volume": float(c["v"])}
            for c in candles
        ])
        df.set_index("time", inplace=True)
        self._candles_cache[asset] = (df, now)
        return df

    # =========================================================== SCAN

    def scan(self) -> list[TradeSignal]:
        # ---- Stage 1: ctx-only pre-filter (0 API call per asset) ----
        # Counters only (no per-asset logging in hot path — avoid spam on 100+ assets)
        n_funding_fail = 0
        n_ctx_invalid = 0
        n_vol_fail = 0
        n_drop_fail = 0
        n_already_open = 0
        candidates: list[tuple[str, dict, float, float, float]] = []
        # (asset, ctx, mark_px, day_vol, drop_pct)
        for asset, ctx in self._universe.iter_assets():
            # Anti-duplicate: never re-enter an asset we already hold. Done here,
            # BEFORE any candle fetch, so dup assets never cost an API call.
            if self._order_manager is not None and asset in self._order_manager.positions:
                n_already_open += 1
                continue
            if not self._passes_funding(ctx):
                n_funding_fail += 1
                continue
            metrics = self._ctx_metrics(ctx)
            if metrics is None:
                n_ctx_invalid += 1
                continue
            mark, day_vol, drop_pct = metrics
            if not self._passes_volume(asset, ctx):
                n_vol_fail += 1
                continue
            candidates.append((asset, ctx, mark, day_vol, drop_pct))

        if not candidates:
            logger.info(
                f"Spot scan: 0 candidates after ctx pre-filter "
                f"(funding={n_funding_fail}, ctx_invalid={n_ctx_invalid}, "
                f"volume={n_vol_fail}, drop={n_drop_fail})"
            )
            return []

        # Sort by day_vol DESC: prioritize the most liquid assets for Stage 2 evaluation.
        # The dayDrop pre-filter was removed — Stage 2 compute_drop_pct(df, 72) is the
        # authoritative drop check now (6h timeframe, consistent with the strategy spec).
        candidates.sort(key=lambda t: t[3], reverse=True)
        capped = candidates[:MAX_CANDIDATES_PER_CYCLE]
        logger.info(
            f"Spot scan: {len(candidates)} ctx-filter survivors, "
            f"evaluating top {len(capped)} (cap={MAX_CANDIDATES_PER_CYCLE})"
        )

        # ---- Stage 2: 5m candles + indicators (1 API call per survivor) ----
        # Per-asset debug logging is OK here (≤ MAX_CANDIDATES_PER_CYCLE iterations).
        # New spec: ALL of drop / green / stoch_xover / macd_turn / vol_burst must
        # hold on the latest CLOSED candle (iloc[-2]).
        n_candle_fail = 0
        n_insufficient_data = 0
        n_ema60_fail = 0
        n_ema_cross_fail = 0
        n_green_fail = 0
        n_stoch_fail = 0
        n_macd_fail = 0
        n_vol_burst_fail = 0
        min_bars_needed = MIN_BARS_NEEDED
        signals: list[TradeSignal] = []
        for i, (asset, ctx, mark, day_vol, drop_pct) in enumerate(capped):
            # Throttle untuk smoothing burst (defense in depth)
            if i > 0 and CANDLE_FETCH_INTER_CALL_SLEEP_SEC > 0:
                time.sleep(CANDLE_FETCH_INTER_CALL_SLEEP_SEC)

            df = self._fetch_5m_candles(asset)
            if df is None:
                n_candle_fail += 1
                logger.debug(f"{asset} | verdict=FAIL candle_fetch")
                continue
            if len(df) < min_bars_needed:
                n_insufficient_data += 1
                logger.debug(
                    f"{asset} | verdict=FAIL insufficient_data "
                    f"(bars={len(df)} < {min_bars_needed})"
                )
                continue

            # Pure entry gate (extracted): indicators + the six conditions.
            # evaluate_entry never mutates df and reads only CLOSED candles.
            passed, details = evaluate_entry(df)
            conds = details["conds"]
            drop_pct = details["drop_pct"]
            close_last = details["close"]
            ema_fast_last = details["ema_fast"]
            ema_slow_last = details["ema_slow"]
            cond_below_ema = conds["below_ema60"]
            cond_ema_cross = conds["ema_fast_below_slow"]
            cond_green = conds["green"]
            cond_stoch = conds["stoch_xover"]
            cond_macd = conds["macd_turn"]
            cond_vol = conds["vol_burst"]
            if passed:
                verdict = "PASS"
            else:
                failed = [name for name, ok in conds.items() if not ok]
                verdict = "FAIL " + ",".join(failed)
                if not cond_below_ema:
                    n_ema60_fail += 1
                if not cond_ema_cross:
                    n_ema_cross_fail += 1
                if not cond_green:
                    n_green_fail += 1
                if not cond_stoch:
                    n_stoch_fail += 1
                if not cond_macd:
                    n_macd_fail += 1
                if not cond_vol:
                    n_vol_burst_fail += 1

            logger.debug(
                f"{asset} | close={close_last:.6f} | ema10={ema_fast_last:.6f} | "
                f"ema60={ema_slow_last:.6f} | below_ema60={cond_below_ema} | "
                f"ema10<60={cond_ema_cross} | green={cond_green} | "
                f"stoch_xover={cond_stoch} | macd_turn={cond_macd} | "
                f"vol_burst={cond_vol} | verdict={verdict}"
            )

            if not passed:
                continue

            stoch_k = details["stoch_k"]
            vol_ratio = details["vol_ratio"]
            signal = TradeSignal(
                asset=asset,
                price=details["close"],
                timestamp_ms=details["ts_ms"],
                decided_at_ms=int(time.time() * 1000),
                price_candle_close_ms=details["ts_ms"] + TIMEFRAME_MS[SPOT["timeframe"]],
                reason="spot:below_ema60+ema_cross+green+stoch_xover+macd_turn+vol_burst",
                indicators_snapshot={
                    "stoch_k": details["stoch_k"],
                    "stoch_d": details["stoch_d"],
                    "macd_hist": details["macd_hist"],
                    "ema_fast": ema_fast_last,
                    "ema_slow": ema_slow_last,
                    "volume_ratio": vol_ratio,
                    "drop_pct": drop_pct,
                    "day_ntl_vlm": day_vol,
                    "timeframe": SPOT["timeframe"],
                    "stoch_params": [
                        SPOT["stoch_rsi_length"],
                        SPOT["stoch_rsi_k_smooth"],
                        SPOT["stoch_rsi_d_smooth"],
                    ],
                },
                strategy_type="spot",
                leverage=SPOT["leverage"],
                is_long=True,
                sl_mode="pct",
            )
            signals.append(signal)
            logger.info(
                f"SIGNAL: {asset} | entry=${signal.price:.4f} | "
                f"stoch_k={stoch_k:.1f} | drop={drop_pct:.2f}% | vol_ratio={vol_ratio:.2f}x"
            )
            if len(signals) >= 3:
                break

        # End-of-scan summary
        logger.info(
            f"Scan complete: {len(capped)} evaluated, {len(signals)} signals | "
            f"stage2_filters: below_ema60={n_ema60_fail}, ema_cross={n_ema_cross_fail}, "
            f"green={n_green_fail}, stoch={n_stoch_fail}, macd={n_macd_fail}, "
            f"vol_burst={n_vol_burst_fail}, candle_fail={n_candle_fail}, "
            f"insufficient_data={n_insufficient_data} | "
            f"stage1_filters: drop={n_drop_fail}, volume={n_vol_fail}, "
            f"funding={n_funding_fail}, ctx_invalid={n_ctx_invalid}, "
            f"already_open={n_already_open}"
        )

        if not signals:
            rejections = {
                "below_ema60": n_ema60_fail,
                "ema_cross": n_ema_cross_fail,
                "green": n_green_fail,
                "stoch_xover": n_stoch_fail,
                "macd_turn": n_macd_fail,
                "vol_burst": n_vol_burst_fail,
                "candle_fetch": n_candle_fail,
                "insufficient_data": n_insufficient_data,
            }
            top_name, top_count = max(rejections.items(), key=lambda x: x[1])
            if top_count == 0:
                logger.info("No signals this cycle. No stage2 rejections recorded.")
            else:
                logger.info(
                    f"No signals this cycle. Top rejection reason: "
                    f"{top_name} ({top_count}/{len(capped)})"
                )
        return signals
