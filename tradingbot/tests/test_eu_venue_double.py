"""Offline recovery with a hypothetical EU venue; no credentials or transport."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from tests.fakes.eu_venue import EUVenueDouble
from tradingbot.app.protection import ProtectionManager
from tradingbot.domain import OrderType, Side
from tradingbot.execution.journal_broker import JournalBroker
from tradingbot.execution.models import ExecStatus, LiquidityRole, Order
from tradingbot.store import make_session_factory
from tradingbot.store.journal import Journal

NOW = datetime(2026, 12, 12, tzinfo=UTC)
SYMBOL = "BTC/USDC"


@pytest.fixture
def journal(tmp_path):
    path = tmp_path / "usdc.db"
    make_session_factory(f"sqlite:///{path}")
    return Journal(path, 206, "USDC", clock=lambda: NOW)


def restart(journal, venue):
    return JournalBroker(Journal(journal.path, 206, "USDC", clock=lambda: NOW), venue)


def order(key="entry", side=Side.BUY, units=1):
    return Order(
        key, SYMBOL, side, units, OrderType.MARKET, LiquidityRole.TAKER, 100, 100, stop_price=90
    )


def fill(key, units, price=100, fee=".1"):
    return {
        "id": key,
        "units": str(units),
        "price": str(price),
        "fee": fee,
        "fee_currency": "USDC",
        "timestamp": NOW.isoformat(),
    }


async def test_history_after_lost_submit_and_overlapping_execution_pages(journal):
    venue = EUVenueDouble()
    venue.lose_next_reply = True
    with pytest.raises(TimeoutError):
        await JournalBroker(journal, venue).place_order(order())
    assert journal.order("entry")["state"] == "unknown"
    venue.available = False
    with pytest.raises(RuntimeError, match="inconclusive"):
        await restart(journal, venue).recover_all()
    venue.available = True

    # Closed order drops from open-order list before execution history catches up.
    venue.publish_history("entry", "filled", 1, final=True)
    venue.publish_executions("entry", [fill("one", ".4")])
    await restart(journal, venue).recover_all()
    assert journal.order("entry")["state"] == "partial"
    assert journal.cash() == Decimal("165.9")
    venue.publish_executions("entry", [fill("one", ".4")], [fill("one", ".4"), fill("two", ".6")])
    await restart(journal, venue).recover_all()
    assert journal.order("entry")["state"] == "filled"
    assert journal.cash() == Decimal("105.8")
    assert journal.snapshot().get(SYMBOL).units == 1
    assert (await restart(journal, venue).place_order(order())).status == ExecStatus.SKIPPED
    assert venue.submissions == 1


async def test_canceled_order_requires_final_history_and_late_execution(journal):
    venue = EUVenueDouble()
    broker = JournalBroker(journal, venue)
    await broker.place_order(order())
    venue.publish_history("entry", "canceled", ".4", final=True)
    await restart(journal, venue).recover_all()
    assert journal.order("entry")["state"] == "unknown"
    venue.publish_executions("entry", [fill("late", ".4")])
    venue.publish_history("entry", "canceled", ".4", final=False)
    await restart(journal, venue).recover_all()
    assert journal.order("entry")["state"] == "partial"
    venue.publish_history("entry", "canceled", ".4", final=True)
    await restart(journal, venue).recover_all()
    assert journal.order("entry")["state"] == "canceled"
    assert not journal.pending()
    assert journal.cash() == Decimal("165.9")
    assert journal.snapshot().get(SYMBOL).units == 0.4
    assert venue.submissions == 1


async def test_conflicting_execution_pages_rollback_atomically(journal):
    venue = EUVenueDouble()
    await JournalBroker(journal, venue).place_order(order())
    venue.publish_history("entry", "filled", 1, final=True)
    venue.publish_executions(
        "entry", [fill("same", ".4")], [fill("same", ".4", 101), fill("two", ".6")]
    )
    with pytest.raises(ValueError, match="Conflicting"):
        await restart(journal, venue).recover_all()
    assert journal.cash() == 206 and not journal.snapshot().positions
    assert journal.pending()


async def test_stop_amends_same_identity_after_partial_entry(journal):
    venue = EUVenueDouble()
    await JournalBroker(journal, venue).place_order(order())
    venue.publish_history("entry", "partial", ".4")
    venue.publish_executions("entry", [fill("one", ".4")])
    await restart(journal, venue).recover_all()
    venue.inventory[SYMBOL] = Decimal(".4")
    await ProtectionManager(journal, venue).ensure(SYMBOL)
    key = next(iter(venue.stops))
    assert venue.stops[key]["units"] == Decimal(".4")

    venue.publish_history("entry", "filled", 1, final=True)
    venue.publish_executions("entry", [fill("one", ".4"), fill("two", ".6")])
    await restart(journal, venue).recover_all()
    venue.inventory[SYMBOL] = Decimal(1)
    await ProtectionManager(journal, venue).ensure(SYMBOL)
    assert list(venue.stops) == [key]
    assert venue.stops[key]["units"] == 1


async def test_protection_ack_is_rejected_when_position_changes_in_flight(journal):
    venue = EUVenueDouble()
    await JournalBroker(journal, venue).place_order(order())
    venue.publish_history("entry", "partial", ".4")
    venue.publish_executions("entry", [fill("one", ".4")])
    await restart(journal, venue).recover_all()

    async def late_fill(key, symbol, units, stop):
        journal.reconcile("entry", "filled", [fill("two", ".6")])
        return {"state": "open", "id": "stale", "units": units, "stop": stop}

    with pytest.raises(RuntimeError, match="Position changed"):
        await ProtectionManager(journal, AsyncMock(ensure_stop=late_fill)).ensure(SYMBOL)
    with journal.connection() as db:
        assert db.execute("SELECT protection FROM position_journal").fetchone()[0] == "pending"


@pytest.mark.parametrize("stop_wins", [True, False])
async def test_hypothetical_stop_vs_sale_cancel_race(stop_wins):
    # Deliberately isolated from the Journal: actual protective execution
    # reconciliation into the Journal is still an UNIMPLEMENTED release gate.
    venue = EUVenueDouble()
    venue.inventory[SYMBOL] = Decimal(1)
    await venue.ensure_stop("protection", SYMBOL, 1, 90)
    assert venue.request_stop_cancel("protection") == "cancel_pending"
    with pytest.raises(RuntimeError, match="uncertain"):
        venue.simulated_sale(SYMBOL, 1)
    if stop_wins:
        result = venue.trigger_stop("protection", 82)
        assert result["price"] == 82  # gap does not guarantee the trigger price
        assert venue.confirm_stop_cancel("protection") == "filled"
        with pytest.raises(RuntimeError, match="inventory"):
            venue.simulated_sale(SYMBOL, 1)
        assert len(venue.stop_fills) == 1
    else:
        assert venue.confirm_stop_cancel("protection") == "canceled"
        venue.simulated_sale(SYMBOL, 1)
        assert venue.trigger_stop("protection", 82) is None
        assert not venue.stop_fills
    assert venue.inventory[SYMBOL] == 0


async def test_conflicting_exchange_order_identity_never_applies_fill(journal):
    venue = EUVenueDouble()
    await JournalBroker(journal, venue).place_order(order())
    original = journal.order("entry")["exchange_id"]
    venue.orders["entry"]["exchange_id"] = "different-fake-order"
    venue.publish_history("entry", "filled", 1, final=True)
    venue.publish_executions("entry", [fill("one", 1)])
    with pytest.raises(ValueError, match="Conflicting exchange order identity"):
        await restart(journal, venue).recover_all()
    assert journal.order("entry")["exchange_id"] == original
    assert journal.cash() == 206 and not journal.snapshot().positions
    assert journal.pending()
    venue.orders["entry"]["exchange_id"] = original
    await restart(journal, venue).recover_all()
    assert journal.cash() == Decimal("105.9")


@pytest.mark.parametrize("bad_id", ["", " ", 123, True])
def test_invalid_exchange_order_identity_is_rejected(journal, bad_id):
    journal.prepare(order(), 90)
    with pytest.raises(ValueError, match="Invalid exchange order identity"):
        journal.reconcile("entry", "filled", [fill("one", 1)], exchange_id=bad_id)
    assert journal.order("entry")["state"] == "prepared"
    assert journal.cash() == 206
