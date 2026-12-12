"""In-memory EU venue contract model, NOT a Bybit protocol implementation.

Independent order history and execution feeds allow deterministic lag, lost
replies and duplicates. The native-stop model is a hypothetical reserve and
cancel policy; it does not assert that Bybit EU supports that policy.
"""

import json
from copy import deepcopy
from decimal import Decimal


class EUVenueDouble:
    def __init__(self):
        self.orders = {}
        self.submissions = 0
        self.lose_next_reply = False
        self.available = True
        self.stops = {}
        self.stop_fills = []
        self.inventory = {}

    async def submit(self, order, record):
        key = record["id"]
        plan = json.loads(record["payload"])
        if not plan["symbol"].endswith("/USDC"):
            raise ValueError("This test model only accepts USDC")
        if key in self.orders:
            raise AssertionError("Unexpected resubmission of an existing identity")
        self.submissions += 1
        self.orders[key] = {
            "exchange_id": f"fake-eu-{key}",
            "open": True,
            "history": None,
            "pages": [],
        }
        if self.lose_next_reply:
            self.lose_next_reply = False
            raise TimeoutError("Synthetic accepted request with lost reply")
        return await self.lookup(record)

    def publish_history(self, key, state, cumulative_units, *, final=False):
        self.orders[key]["history"] = {
            "status": state,
            "units": Decimal(str(cumulative_units)),
            "final": final,
        }
        if state in ("canceled", "filled", "rejected"):
            self.orders[key]["open"] = False

    def publish_executions(self, key, *pages):
        self.orders[key]["pages"] = deepcopy(pages)

    async def lookup(self, record):
        if not self.available or record["id"] not in self.orders:
            return None
        row = self.orders[record["id"]]
        history = row["history"]
        executions = [e for page in row["pages"] for e in page]
        # Deduplicate for completeness accounting, while delivering all records
        # to Journal (which must independently detect conflicting duplicates).
        unique = {e["id"]: e for e in executions}
        total = sum((Decimal(str(e["units"])) for e in unique.values()), Decimal(0))
        if history is None:
            state = "open" if row["open"] else "unknown"
            final = False
        else:
            state = history["status"]
            final = history["final"] and total == history["units"]
            if state in ("filled", "rejected", "canceled") and not final:
                state = "unknown"
        return {
            "status": state,
            "final": final,
            "exchange_id": row["exchange_id"],
            "executions": executions,
        }

    async def ensure_stop(self, key, symbol, units, stop):
        units, stop = Decimal(str(units)), Decimal(str(stop))
        current = self.stops.get(key)
        if current and (current["state"] != "open" or current["symbol"] != symbol):
            raise RuntimeError("Reconcile old protection before replacing it")
        if self.inventory.get(symbol, Decimal(0)) != units or units <= 0:
            raise RuntimeError("Cannot reserve unverified holdings")
        if any(
            s["symbol"] == symbol and s["state"] in ("open", "cancel_pending")
            for k, s in self.stops.items()
            if k != key
        ):
            raise RuntimeError("Only one protective identity per position in this model")
        self.stops[key] = {
            "id": f"fake-stop-{key}",
            "symbol": symbol,
            "units": units,
            "stop": stop,
            "state": "open",
        }
        return deepcopy(self.stops[key])

    def request_stop_cancel(self, key):
        stop = self.stops[key]
        if stop["state"] == "open":
            stop["state"] = "cancel_pending"
        return stop["state"]

    def confirm_stop_cancel(self, key):
        stop = self.stops[key]
        if stop["state"] == "cancel_pending":
            stop["state"] = "canceled"
        return stop["state"]

    def trigger_stop(self, key, price):
        stop = self.stops[key]
        price = Decimal(str(price))
        if stop["state"] not in ("open", "cancel_pending") or price > stop["stop"]:
            return None
        units = stop["units"]
        self.inventory[stop["symbol"]] -= units
        stop["state"] = "filled"
        fill = {"id": f"fake-fill-{key}", "units": units, "price": price}
        self.stop_fills.append(fill)
        return deepcopy(fill)

    def simulated_sale(self, symbol, units):
        units = Decimal(str(units))
        if any(
            s["symbol"] == symbol and s["state"] in ("open", "cancel_pending")
            for s in self.stops.values()
        ):
            raise RuntimeError("Protection outcome still uncertain")
        if not 0 < units <= self.inventory.get(symbol, Decimal(0)):
            raise RuntimeError("Sale exceeds reconciled inventory")
        self.inventory[symbol] -= units
