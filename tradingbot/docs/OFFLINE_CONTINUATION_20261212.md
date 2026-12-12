# Offline continuation — 2026-12-12

## Baseline and scope

- Reviewed draft PR #2 at `7b1fbd4f5c9a30be9b1a2490396a37ee66e96f12`,
  branch `codex/tradingbot-offline-recovery-20261125`. PR remained open and draft.
- Verified the README/HANDOFF SHA-256 against the supplied manifest; 174 of
  175 listed project files matched the checked-out source byte-for-byte.
  The untracked research loss log `bad_trades/own_losses_2026W24.jsonl` was
  absent. Historical artifacts and baseline snapshots were not supplied.
- No real venue requests, private keys, AWS access, service start, orders,
  deployment, configuration activation, or PR merge. Dependency installation
  and GitHub access were separate from runtime testing.

## Review of DAILY_ALGORITHM_REVIEW.md against the checkout

| Claim / control | Source and finding |
| --- | --- |
| 50/15 completed daily bars, strict breakout, fixed lower-channel/99% stop | `strategy/trend.py`, `strategy/daily_policy.py`, `app/runner.py`: consistent for the configured profile; forming bar dropped, required window checked. |
| Shared marked cash/equity and current-ask sizing | `app/runner.py`, `risk/engine.py`: consistent; entry budget uses current ask, configured fee allowance and cash buffer; risk rechecked using fresh snapshot after approval. Not a fill-price guarantee. |
| Stable identity and journal before submission | `execution/pipeline.py`, `execution/journal_broker.py`, `store/journal.py`: consistent; a claim and order plan are separate transactions. Failed claims are not automatically retried. |
| Net cost, duplicate execution, restart recovery | `store/journal.py`: transactional fills and cost accounting; unknown order blocks new account entry. Only pending orders automatically recovered. |
| Stop independent of candle retrieval | `app/runner.py`: local stop task exists independently, but depends on process, quotes, portfolio and broker; it is not venue protection. |
| EU USDC paper only; no real execution | `config.bybiteu-daily-paper.yaml`, `__main__.py`, `execution/broker.py`: active profile uses USDC and paper-only broker; live build guard remains. |
| Daily limits | `risk/engine.py`, `store/journal.py`: caps on *entry* count and entry notional, not a cap on all buy and sell transactions. |

### Findings to retain as release blockers

1. **Fixed in this continuation:** `Journal.reconcile` formerly replaced an
   already-bound exchange order identity via `COALESCE(new, old)` even when
   it conflicted with the saved identity. It now rejects conflicting or
   malformed reported identities before applying executions. Regression cases
   confirm rollback and successful recovery using the original identity.
2. Order-history finality is adapter-dependent. Pending-only recovery cannot
   discover a newly surfaced execution once a plan is marked terminal.
   A real adapter needs authenticated execution history pagination,
   stable identity mapping, complete cumulative execution evidence and
   explicit finality for *all* terminal states; a cancellation response or
   absent open order is not proof. No such adapter is enabled here.
3. `ProtectionManager.ensure` verifies coverage at acknowledgement time
   but is not invoked by the active paper-runner wiring. A subsequent venue
   stop trigger, cancellation or disappearance is not reconciled by this
   interface. Native stop fills require their own durable prepared identity,
   history/recovery and coordination with discretionary sales; race simulation
   below does not implement that production integration.
4. `protection_once` handles holdings sequentially; a ticker or exit failure
   can abort that pass before later holdings are checked. The outer loop
   retries; this cannot provide independent per-asset protection under outage.
5. The configured symbol iteration order may affect shared-cash allocation.
   Reordered universe, fresh-account and alternative-exposure comparisons
   require a new, genuine dataset and paper period. The existing parameter
   selection and USDT replay do not answer those questions.
6. Signal identity includes channel periods and quote pair. Changes to strategy
   parameters or migration can create another identity for an economic signal.
   There is no certified migration/claim-release policy.
7. The historical `scripts/replay_daily_runner.py` fixes the USDT research
   profile, consumes base-only filenames and uses its own simulated execution
   assumptions. It must not be used to label results as USDC. A future
   quote-specific replay must explicitly use validated USDC inputs and actual
   fee/spread/lot-size evidence. No prior research return has been reclassified.

## New offline tests

- `backtest/usdc_data.py` loads an explicitly quote-labelled and SHA-256
  checked daily/hourly CSV range. This is a research-input gate, not data
  acquisition or proof of vendor data authenticity. No USDT fallback.
- `tests/test_usdc_data.py` uses synthetic fixtures for all seven configured
  USDC pairs, checks daily Donchian signals, quote-specific identity, complete
  UTC grids, malformed data, mislabeled quote/source/range and byte tampering.
- `tests/fakes/eu_venue.py` is a test-only in-memory contract model; it is
  intentionally not an implementation of Bybit V5 or EU semantics.
- `tests/test_eu_venue_double.py` tests the real JournalBroker/Journal using
  a simulated lost submission response, history/overlapping execution pages,
  partial/late fills, duplicate and conflicting records, cancellation finality
  and restart; also tests ProtectionManager coverage updates and stale
  acknowledgement when the position changes. Standalone stop/cancel races
  model hypothetical reservation, both event orderings and a price gap.
  They do not establish real venue behavior or integration of stop fills.

### Preparing genuine USDC data later (offline format)

For each exact pair, supply files such as `BTCUSDC_1d.csv` and
`BTCUSDC_1h.csv`, with columns
`timestamp,open,high,low,close,volume`. Timestamps are canonical integer UTC
milliseconds at bar open. A `manifest.json` in the same directory contains:

```json
{
  "quote": "USDC",
  "files": {
    "BTCUSDC_1d.csv": {
      "symbol": "BTC/USDC",
      "timeframe": "1d",
      "start": "2026-01-01",
      "end_exclusive": "2026-02-21",
      "source": "exact vendor, market and archive identifier",
      "sha256": "SHA-256 of exact CSV bytes"
    }
  }
}
```

Dates and metadata above illustrate the schema, not available data.
Include the full pre-period warmup and every bar in the requested range.
Any suspension needs separately verified evidence and an explicitly reviewed
policy; the new strict loader does not silently fill gaps.
With the appropriate manifest, load a range in offline research code via
`load_usdc_candles(root, symbol="BTC/USDC", timeframe="1d", start=..., end_exclusive=...)`.
Reconcile hourly/daily OHLCV and assess actual fee/spread/precision/min-notional
before a new replay. Hashes detect subsequent byte changes, not fake labels.

## Test evidence

Baseline: 446 passed (10.74s), following the existing `scripts/offline_test.py`.
After changes: 482 passed (8.28s), 36 additional tests. Ruff passes for the
new modules; the existing journal module has pre-existing lint diagnostics.
Local Python 3.12.16, ccxt 4.5.97, pytest 9.2.0, pytest-asyncio 1.5.0,
SQLAlchemy 2.1.10, pydantic 2.13.4. The Python guard self-checks that IP
networking and .env access are blocked and uses temporary state. Linux
`unshare --net` was unavailable (operation not permitted); no claim of
OS-level network namespace isolation. This is not new AWS evidence.

## Forward-paper preparation and gates

- Keep the EU paper profile, isolated journal, fixed strategy version and
  documented starting state. Do not modify the profile to allow live orders.
- Before a forward period: establish quote-specific provenance and verified
  market metadata; freeze the observation period and baseline; select simple
  exposure comparisons before inspecting results; record execution assumptions,
  count/trade concentration, drawdown, fees, incomplete data and downtime.
- No new performance estimate from synthetic fixtures. All handoff live-release
  gates remain open, including real EU authentication, account permissions,
  cost/lot-size and native stops, recovery, third-asset fees, holdings migration,
  operational resilience and new paper observations.
