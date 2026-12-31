"""
In-memory Hyperliquid fake for order-path tests. One object plays both the SDK
`Exchange` and `Info` clients, with the response shapes the real API returns:

  order / market_open / market_close:
    {"status": "ok", "response": {"type": "order", "data": {"statuses": [
        {"filled": {"totalSz": "0.5", "avgPx": "102.0", "oid": 1001}}]}}}
    in-band rejection: statuses [{"error": "Order could not immediately match ..."}]
    trigger order: statuses [{"resting": {"oid": 1002}}]
    market_close with no open position returns None (as the SDK does).
  user_state.assetPositions[].position: coin, szi, entryPx, leverage{type,value}
  user_fills_by_time: coin, px, sz, side "B"/"A", time, startPosition, dir,
    closedPnl, hash, oid, crossed, fee, tid, feeToken, cloid (when one was sent)
  query_order_by_cloid: {"status": "order", "order": {"order": {...}, "status": ...}}
    or {"status": "unknownOid"}

Partial history: `split[coin] = n` makes each execution n fills of one order;
`lag[coin] = k` hides every fill but the first of the next k executions from
user_fills_by_time until `reveal()` (the history lags the order answer).
cancel of an order that is not resting answers in-band:
    statuses [{"error": "Order was never placed, already canceled, or filled. asset=0"}]

Faults: `fail(method, when="before"|"after", times=1)` raises TimeoutError
before the call does anything, or after it has taken effect (outcome unknown
to the caller). Never touches the network.
"""
import time

FEE_RATE = 0.00045


class FakeHL:
    def __init__(self, mids=None, sz_decimals=4):
        self.mids = dict(mids or {})
        self.sz_decimals = sz_decimals
        self.positions = {}        # coin -> {"szi", "entry_px", "leverage"}
        self.fills = []
        self.orders = {}           # cloid -> {"coin", "oid", "status"}
        self.triggers = {}         # oid -> {"coin", "is_buy", "sz", "trigger_px"}
        self.fill_fraction = {}    # coin -> fraction of an IOC order that fills
        self.reject_next = {}      # coin -> in-band error text for the next IOC
        self.slippage = {}         # coin -> fraction: buys fill above, sells below the mid
        self._faults = []          # [method, when, times]
        self._oid = 1000
        self._tid = 1
        self.calls = []            # (method, args) for every order-path call
        self.split = {}            # coin -> fills per execution (one order, n tids)
        self.lag = {}              # coin -> executions whose later fills are hidden
        self.hidden = set()        # tids user_fills_by_time does not show yet

    # ------------------------------------------------------------ test controls
    def fail(self, method, when="before", times=1, exc=None):
        self._faults.append([method, when, times, exc])

    def _fault(self, method, when):
        for f in self._faults:
            if f[0] == method and f[1] == when and f[2] > 0:
                f[2] -= 1
                raise f[3] if f[3] is not None else TimeoutError(
                    f"injected {when}-fault in {method}")

    def now_ms(self):
        return int(time.time() * 1000)

    def set_mid(self, coin, px):
        self.mids[coin] = float(px)

    def open_external(self, coin, is_long, size, px, leverage=1):
        """A position opened outside the bot (manual trade): fills, no cloid."""
        self.set_mid(coin, px)
        self.update_leverage(leverage, coin)
        self.positions.setdefault(coin, {"szi": 0.0, "entry_px": 0.0, "leverage": leverage})
        self._execute(coin, is_long, size, reduce_only=False, cloid=None)
        return self.fills[-1]

    def reveal(self):
        self.hidden.clear()

    def place_foreign_stop(self, coin, is_buy, sz, trigger_px):
        """A reduce-only stop the bot did not place (the owner's own order)."""
        oid = self._next_oid()
        self.triggers[oid] = {"coin": coin, "is_buy": is_buy, "sz": float(sz),
                              "trigger_px": float(trigger_px)}
        return oid

    def szi(self, coin):
        return self.positions.get(coin, {}).get("szi", 0.0)

    def sold(self, coin, closing_long=True):
        """Total size closed on `coin` (sells for a long, buys for a short)."""
        d = "Close Long" if closing_long else "Close Short"
        return round(sum(float(f["sz"]) for f in self.fills
                         if f["coin"] == coin and f["dir"] == d), 10)

    def trigger_stops(self, coin):
        """Fire every resting trigger on `coin` that the current mid has crossed."""
        px = self.mids[coin]
        for oid, t in list(self.triggers.items()):
            if t["coin"] != coin:
                continue
            hit = px >= t["trigger_px"] if t["is_buy"] else px <= t["trigger_px"]
            if hit:
                del self.triggers[oid]
                self._execute(coin, t["is_buy"], t["sz"], reduce_only=True,
                              cloid=None, oid=oid, px=px)

    # ------------------------------------------------------------- execution
    def _next_oid(self):
        self._oid += 1
        return self._oid

    def _execute(self, coin, is_buy, sz, reduce_only, cloid, oid=None, px=None):
        """Fill up to `sz` at the mid (moved by `slippage`); returns (size, oid)."""
        if px is None:
            slip = self.slippage.get(coin, 0.0)
            px = self.mids[coin] * (1 + slip if is_buy else 1 - slip)
        px = float(px)
        pos = self.positions.get(coin, {"szi": 0.0, "entry_px": 0.0, "leverage": 1})
        start = pos["szi"]
        if reduce_only:
            if start == 0 or (start > 0) == is_buy:
                return 0.0, oid
            sz = min(sz, abs(start))
        sz = round(sz, self.sz_decimals)
        if sz <= 0:
            return 0.0, oid
        oid = oid or self._next_oid()
        signed = sz if is_buy else -sz
        end = round(start + signed, 10)
        opening = abs(end) > abs(start)
        if opening:
            tot = abs(start) + sz
            pos["entry_px"] = (abs(start) * pos["entry_px"] + sz * px) / tot
            d = "Open Long" if end > 0 else "Open Short"
            closed_pnl = 0.0
        else:
            d = "Close Long" if start > 0 else "Close Short"
            closed_pnl = (px - pos["entry_px"]) * sz * (1 if start > 0 else -1)
        pos["szi"] = end
        if abs(end) < 1e-12:
            self.positions.pop(coin, None)
        else:
            self.positions[coin] = pos
        n = max(1, int(self.split.get(coin, 1)))
        parts = [round(sz / n, self.sz_decimals)] * (n - 1)
        parts.append(round(sz - sum(parts), self.sz_decimals))
        hide = self.lag.get(coin, 0) > 0
        if hide:
            self.lag[coin] -= 1
        run = start
        for i, part in enumerate(p for p in parts if p > 0):
            fill = {"coin": coin, "px": str(px), "sz": str(part),
                    "side": "B" if is_buy else "A",
                    "time": self.now_ms(), "startPosition": str(run), "dir": d,
                    "closedPnl": str(round(closed_pnl * part / sz, 8)),
                    "hash": f"0x{self._tid:064x}", "oid": oid, "crossed": True,
                    "fee": str(round(part * px * FEE_RATE, 8)),
                    "tid": self._tid, "feeToken": "USDC"}
            if cloid is not None:
                fill["cloid"] = cloid
            if hide and i > 0:
                self.hidden.add(self._tid)
            self._tid += 1
            run = round(run + (part if is_buy else -part), 10)
            self.fills.append(fill)
        return sz, oid

    def _ioc(self, coin, is_buy, sz, reduce_only, cloid):
        cloid = _cloid_str(cloid)
        if coin in self.reject_next:
            err = self.reject_next.pop(coin)
            if cloid:
                self.orders[cloid] = {"coin": coin, "oid": self._next_oid(), "status": "rejected"}
            return {"status": "ok", "response": {"type": "order", "data": {
                "statuses": [{"error": err}]}}}
        want = round(sz * self.fill_fraction.get(coin, 1.0), self.sz_decimals)
        filled, oid = self._execute(coin, is_buy, want, reduce_only, cloid)
        if cloid:
            self.orders[cloid] = {"coin": coin, "oid": oid or self._next_oid(),
                                  "status": "filled" if filled > 0 else "canceled"}
        if filled <= 0:
            return {"status": "ok", "response": {"type": "order", "data": {"statuses": [
                {"error": "Order could not immediately match against any resting orders. asset=0"}]}}}
        return {"status": "ok", "response": {"type": "order", "data": {"statuses": [
            {"filled": {"totalSz": str(filled), "avgPx": self.fills[-1]["px"], "oid": oid}}]}}}

    # ------------------------------------------------------------ Exchange API
    def update_leverage(self, leverage, name, is_cross=True):
        self.positions.setdefault(name, {"szi": 0.0, "entry_px": 0.0, "leverage": leverage})
        self.positions[name]["leverage"] = leverage
        if self.positions[name]["szi"] == 0:
            self.positions.pop(name)
        return {"status": "ok", "response": {"type": "default"}}

    def market_open(self, name, is_buy, sz, px=None, slippage=0.05, cloid=None, builder=None):
        self.calls.append(("market_open", (name, is_buy, sz)))
        self._fault("market_open", "before")
        r = self._ioc(name, is_buy, sz, False, cloid)
        self._fault("market_open", "after")
        return r

    def market_close(self, coin, sz=None, px=None, slippage=0.05, cloid=None, builder=None):
        self.calls.append(("market_close", (coin, sz)))
        self._fault("market_close", "before")
        szi = self.szi(coin)
        if szi == 0:
            return None
        r = self._ioc(coin, szi < 0, sz if sz else abs(szi), True, cloid)
        self._fault("market_close", "after")
        return r

    def order(self, name, is_buy, sz, limit_px, order_type, reduce_only=False, cloid=None,
              builder=None):
        self.calls.append(("order", (name, is_buy, sz, limit_px)))
        self._fault("order", "before")
        if "trigger" in order_type:
            oid = self._next_oid()
            self.triggers[oid] = {"coin": name, "is_buy": is_buy, "sz": float(sz),
                                  "trigger_px": float(order_type["trigger"]["triggerPx"])}
            if cloid is not None:
                self.triggers[oid]["cloid"] = _cloid_str(cloid)
            r = {"status": "ok", "response": {"type": "order", "data": {"statuses": [
                {"resting": {"oid": oid}}]}}}
        else:
            r = self._ioc(name, is_buy, sz, reduce_only, cloid)
        self._fault("order", "after")
        return r

    def cancel(self, name, oid):
        self.calls.append(("cancel", (name, oid)))
        self._fault("cancel", "before")
        if self.triggers.pop(oid, None) is None:
            r = {"status": "ok", "response": {"type": "cancel", "data": {"statuses": [
                {"error": "Order was never placed, already canceled, or filled. asset=0"}]}}}
        else:
            r = {"status": "ok", "response": {"type": "cancel", "data": {"statuses": ["success"]}}}
        self._fault("cancel", "after")
        return r

    # ---------------------------------------------------------------- Info API
    def user_state(self, address, dex=""):
        self._fault("user_state", "before")
        return {"assetPositions": [
            {"type": "oneWay", "position": {
                "coin": c, "szi": str(p["szi"]), "entryPx": str(p["entry_px"]),
                "leverage": {"type": "isolated", "value": p["leverage"]}}}
            for c, p in self.positions.items() if p["szi"] != 0],
            "marginSummary": {"accountValue": "1000.0"}}

    def user_fills_by_time(self, address, start_time, end_time=None, aggregate_by_time=False):
        self._fault("user_fills_by_time", "before")
        out = [f for f in self.fills if f["time"] >= start_time
               and (end_time is None or f["time"] <= end_time)
               and f["tid"] not in self.hidden]
        return [dict(f) for f in out[:2000]]

    def user_fills(self, address):
        self._fault("user_fills", "before")
        return [dict(f) for f in reversed(self.fills[-2000:])]

    def frontend_open_orders(self, address):
        self._fault("frontend_open_orders", "before")
        return [{"coin": t["coin"], "oid": oid, "reduceOnly": True, "isTrigger": True,
                 "sz": str(t["sz"]), "triggerPx": str(t["trigger_px"]),
                 "side": "B" if t["is_buy"] else "A",
                 **({"cloid": t["cloid"]} if t.get("cloid") else {})}
                for oid, t in self.triggers.items()]

    def query_order_by_cloid(self, user, cloid):
        self._fault("query_order_by_cloid", "before")
        o = self.orders.get(_cloid_str(cloid))
        if o is None:
            return {"status": "unknownOid"}
        return {"status": "order", "order": {"order": {"coin": o["coin"], "oid": o["oid"],
                                                        "cloid": _cloid_str(cloid)},
                                              "status": o["status"]}}

    def meta(self):
        return {"universe": [{"name": c, "szDecimals": self.sz_decimals} for c in self.mids]}

    def all_mids(self):
        return {c: str(p) for c, p in self.mids.items()}


def _cloid_str(cloid):
    if cloid is None:
        return None
    raw = getattr(cloid, "to_raw", None)
    return raw() if raw else str(cloid)
