"""Optional stop order resting at the broker in case this process dies.

The bot's own exits run in this process. If it crashes, nothing watches the
position. With OPTIONS_BACKUP_STOP_PCT set, each open option position also has
one sell stop at Alpaca, well below the bot's own stop.

Only one sell order may exist per position, so the stop is always canceled and
confirmed gone before the bot sends its own sell.
"""
from __future__ import annotations

import logging
import math
import os
import time
import uuid
from typing import Any, Callable, Dict, Optional

from lavish_core.utils.safety import finite_number, valid_positive

log = logging.getLogger("backup_stop")

SYNC_SECONDS = 15.0
RETRY_SECONDS = 60.0
CLEAR_ATTEMPTS = 6
CLEAR_WAIT_SECONDS = 0.5
TERMINAL = ("filled", "canceled", "expired", "rejected")


def configured_pct() -> float:
    pct = finite_number(os.getenv("OPTIONS_BACKUP_STOP_PCT", "0"), nonnegative=True)
    if pct >= 1:
        raise ValueError("OPTIONS_BACKUP_STOP_PCT must be 0 (off) or below 1")
    return pct


def stop_price(entry_price: float, pct: float) -> Optional[float]:
    raw = entry_price * (1 - pct)
    tick = 0.10 if raw >= 3 else 0.05
    price = round(math.floor(raw / tick + 1e-9) * tick, 2)
    return price if price >= 0.05 else None


class BackupStop:
    def __init__(self, symbol: str, entry_price: float, epoch: Optional[str], pct: float, *, db_path, venue: str,
                 submit: Callable, cancel: Callable, sync: Callable, market_open: Callable[[], bool],
                 quote: Callable, notify: Callable[[str], None], sleep: Callable[[float], None] = time.sleep):
        self.symbol, self.epoch, self.db_path, self.venue = symbol, epoch, db_path, venue
        self.price = stop_price(entry_price, pct)
        self.submit, self.cancel, self.sync = submit, cancel, sync
        self.market_open, self.quote, self.notify = market_open, quote, notify
        self.sleep = sleep
        self.tifs = ["gtc", "day"]
        self.next_place = self.next_sync = 0.0
        self.warned = False
        self.taken = self._filled()

    def _store(self):
        from lavish_core.db.hybrid_store import HybridStore
        return HybridStore(self.db_path)

    def _rows(self, store, live_only=True):
        rows = store.fetchall("SELECT id,status,client_id,qty,meta FROM orders WHERE symbol=? AND side='sell' ORDER BY ts",
                              (self.symbol,))
        import json
        out = []
        for oid, status, client_id, qty, meta in rows:
            data = json.loads(meta or "{}")
            if data.get("backup_stop") and data.get("position_epoch") == self.epoch and not (live_only and status in TERMINAL):
                out.append(dict(id=oid, status=status, client_id=client_id, qty=float(qty), broker_id=data.get("broker_id")))
        return out

    def _fills(self, store):
        ids = [r["id"] for r in self._rows(store, live_only=False)]
        total = notional = 0.0
        for oid in ids:
            qty, value = store.fetchall("SELECT coalesce(sum(qty),0),coalesce(sum(qty*price),0) FROM fills WHERE order_id=?", (oid,))[0]
            total, notional = total + qty, notional + value
        return total, notional

    def _filled(self):
        store = self._store()
        try:
            return self._fills(store)
        finally:
            store.con.close()

    def take_fill(self) -> Optional[Dict[str, float]]:
        """Contracts the stop sold since the last call, already booked in the ledger."""
        total, notional = self._filled()
        qty, value = total - self.taken[0], notional - self.taken[1]
        self.taken = (total, notional)
        return {"qty": int(qty), "price": value / qty} if qty > 0 else None

    def _live(self):
        store = self._store()
        try:
            return self._rows(store)
        finally:
            store.con.close()

    def _warn(self, text: str) -> None:
        log.warning("%s: %s", self.symbol, text)
        if not self.warned:
            self.warned = True
            self.notify(f"⚠️ {self.symbol}: {text}. The bot's own stop is still running, but there is no backup if the bot dies.")

    def keep(self, qty: int) -> None:
        """Make sure one stop for the whole position rests at the broker."""
        now = time.monotonic()
        live = self._live()
        if live:
            stuck = live[0]["status"] in ("pending_submit", "submission_unknown") and now >= self.next_place
            if len(live) > 1 or live[0]["qty"] != qty or stuck:
                self.clear()
            elif now >= self.next_sync:
                self.next_sync = now + SYNC_SECONDS
                self.sync()
            return
        if now < self.next_place or not self.tifs or not self.epoch:
            return
        self.next_place = now + RETRY_SECONDS
        if self.price is None:
            self.tifs = []
            self._warn("contract is too cheap for a backup stop")
            return
        if not self.market_open():
            return
        quote = self.quote(self.symbol)
        if not quote or not valid_positive(quote.get("bid")) or float(quote["bid"]) <= self.price:
            return
        self._place(qty)

    def _place(self, qty: int) -> None:
        from lavish_core.trade.broker_errors import BrokerOrderRejected
        client_id = "backup_" + uuid.uuid4().hex[:24]
        store = self._store()
        try:
            if store.get_position_epoch(self.symbol) != self.epoch:
                return
            oid = store.submit_order(self.symbol, "sell", qty, order_type="stop", limit_price=self.price, tif=self.tifs[0],
                                     venue=self.venue, status="pending_submit", client_id=client_id,
                                     meta={"backup_stop": True, "position_epoch": self.epoch})
            try:
                order = self.submit(contract_symbol=self.symbol, side="sell", qty=qty, order_type="stop",
                                    stop_price=self.price, time_in_force=self.tifs[0], client_order_id=client_id)
                if not isinstance(order, dict) or not order.get("id"):
                    raise ValueError("no order id")
            except BrokerOrderRejected as exc:
                store.set_order_status(oid, "rejected")
                refused = self.tifs.pop(0)
                self.next_place = 0.0
                if not self.tifs:
                    self._warn(f"broker refused the backup stop ({refused}, HTTP {exc.status_code})")
                return
            except Exception as exc:
                store.set_order_status(oid, "submission_unknown")
                log.warning("%s: backup stop outcome unknown (%s)", self.symbol, type(exc).__name__)
                return
            store.set_order_status(oid, "accepted")
        finally:
            store.con.close()
        self.sync()
        log.info("%s: backup stop resting at %.2f for %d contracts", self.symbol, self.price, qty)

    def clear(self) -> bool:
        """Cancel the resting stop. True only once the broker says it is gone."""
        from lavish_core.trade.broker import get_order_by_client_id
        live = self._live()
        if not live:
            return True
        self.next_place = time.monotonic() + RETRY_SECONDS
        gone = all([self._gone(row, get_order_by_client_id) for row in live])
        self.sync()
        return gone

    def _gone(self, row: Dict[str, Any], lookup: Callable) -> bool:
        asked = False
        for attempt in range(CLEAR_ATTEMPTS):
            if attempt:
                self.sleep(CLEAR_WAIT_SECONDS)
            try:
                remote = lookup(row["client_id"])
                if remote is None:
                    store = self._store()
                    try:
                        store.set_order_status(row["id"], "rejected")
                    finally:
                        store.con.close()
                    return True
                if remote.get("status") in TERMINAL:
                    return True
                if not asked:
                    self.cancel(remote["id"])
                    asked = True
            except Exception as exc:
                log.warning("%s: could not cancel backup stop (%s)", self.symbol, type(exc).__name__)
        return False


def cancel_resting(store, symbol: str, *, cancel: Callable, lookup: Callable) -> None:
    """Emergency close: free contracts held by a resting backup stop."""
    for order in store.get_open_orders(symbol):
        if order["meta"].get("backup_stop"):
            remote = lookup(order["client_id"])
            if remote and remote.get("status") not in TERMINAL:
                cancel(remote["id"])
