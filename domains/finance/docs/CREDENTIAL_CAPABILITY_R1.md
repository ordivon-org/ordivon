# Credential capability attestation (R1)

## The contradiction this replaces

The lane used to claim a credential was "read-only verified" because a signed GET
succeeded, then required that same credential to be trade-capable before a test
account could be admitted. At Binance neither half can be proven for one key:

- a successful `USER_DATA` GET proves read authority, never the absence of write grants;
- `futures_account_configuration.can_withdraw` is account state, not an API-key grant;
- the USD-M product has no "read-only" grant, so a futures reader necessarily carries `enableFutures`.

The result was a state machine whose admission branch required
`permissionStanding == READ_ONLY_VERIFIED` and `trade permission is True`, while the
only producer of `READ_ONLY_VERIFIED` required `enableSpotAndMarginTrading is False`.
No real credential could satisfy both.

## Adopted patterns

- **OAuth 2.0 token introspection (RFC 7662)** and **IAM `SimulatePrincipalPolicy`**:
  ask the authority what the principal may do instead of inferring it from behaviour.
  Binance's equivalent is `GET /sapi/v1/account/apiRestrictions`, wrapped by the
  official Wallet SDK as `get_api_key_permission`.
- **Least privilege and separation of duties (NIST SP 800-53 AC-5/AC-6)**: two keys
  with disjoint powers. The observer can read and cannot move funds; the executor can
  submit orders and cannot move funds. One key never serves both roles.
- **Pre-trade capital controls (SEC Rule 15c3-5)**: a venue minimum notional above the
  test capital envelope is a pre-trade rejection, reported before submission rather
  than discovered at the venue.

## Attested facts

`trading/binance_key_permission.py` produces one record per credential:

```
{ source, standing, observed{enableReading, enableWithdrawals,
  permitsUniversalTransfer, enableInternalTransfer, enableSpotAndMarginTrading,
  enableFutures, enableFixApiTrade, ...},
  class, readAttested, tradingCapable, fundSafe, unresolvedGrants, fingerprint }
```

Classes are derived from grants, never accepted from a caller:

| class | meaning |
| --- | --- |
| `OBSERVER_READ_ONLY` | can read, cannot trade, cannot move funds |
| `EXECUTOR_ORDER_CAPABLE` | can read, carries a trading grant, cannot move funds |
| `MIXED_NON_COMPLIANT` | carries a fund-moving grant; usable in neither role |
| `INSUFFICIENT_READ` | cannot read |
| `UNATTESTED` | no provider attestation (fail closed) |

`enableFutures` is recorded in `unresolvedGrants` because Binance exposes no separate
futures read-only grant. Execution still requires a distinct executor key, and the
observer client surface is GET-only.

## Snapshot labels

`permissionStanding` keeps its existing vocabulary plus two truthful values:

- `READ_ONLY_VERIFIED` — class `OBSERVER_READ_ONLY`;
- `ORDER_CAPABLE_READ_ATTESTED` — read attested, trading grant present, fund-safe;
- `NON_COMPLIANT_KEY` — a fund-moving grant is present;
- `USER_DATA_GET_VERIFIED` — a read succeeded but no grant set was attested (legacy);
- `NOT_VERIFIED`.

`readAuthorityStanding` (`READ_ATTESTED` / `UNATTESTED`) is what order
reconciliation consumes: venue facts are usable only when read authority is
attested, regardless of whether the reader key can also trade.

## Admission labels

`evaluate_live_test_account` requires both role facts. Output `standing` is one of:

- `BLOCKED` — at least one blocking reason;
- `ADMITTED_EMPTY_LIVE_TEST_ACCOUNT` — account and both roles qualified, order feasible;
- `ADMITTED_NO_FEASIBLE_ORDER` — account qualified, but the test envelope cannot cover
  the venue minimum (`capital-envelope-below-venue-minimum`, or
  `venue-minimum-not-supplied`).

`orderSubmissionAllowed` stays `False`. Account qualification never mints order
authority, and the external-write lane remains `NOT_ADMITTED`.

## Exact order status

`capture --client-order-id <id>` adds one `GET /fapi/v1/order` scoped to the client
order id (the FIX Order Status Request analogue). This is what makes executed orders
visible at all: a filled order has already left the open-order set, and the broad
USD-M snapshot keeps no order history.

- `-2013 Order does not exist.` is an authoritative absence: `querySucceeded=true`,
  `orderFound=false`. It proves no effect and releases a pending reservation.
- Any other rejection or transport failure is `querySucceeded=false` and proves
  nothing; the reconciliation stays `UNKNOWN`.
- A found order enters `orderHistory`, so the FIX state machine can reach
  `POSITIVE_EXECUTION` once fills reconcile.
- The snapshot carries `exactLookup`; `reconcile_fix_intent` consumes it unless the
  caller supplies a different lookup.

## Live smoke test (one bounded write)

`scripts/run-binance-usdm-live-smoke` places exactly one post-only (GTX) limit order
on an allowlisted symbol at least 2% away from mark, then cancels it and verifies the
result through an exact order lookup. It is not order admission:

- authorized by `canaryModes.liveSmokeTest` only (one intent, cap 6 USDT, DOGEUSDT),
  while the standing automated cap stays 1 quote unit and `orderSubmissionAdmission`
  stays `NOT_ADMITTED`;
- filters (min notional, step, tick, percent-price band) are read from `exchangeInfo`
  at order time; recorded minima are evidence only. On 2026-12-11 the venue reports
  BTCUSDT=50, ETHUSDT=20, DOGEUSDT=5 USDT;
- a lost reply is `UNKNOWN` and is resolved by `query_order`, never resubmitted;
- a fill that happens before the cancel is reported as `FILLED_DURING_SMOKE`, not
  silently closed;
- if the credential can move funds, the run requires `--accept-mixed-credential-risk`
  and the receipt records `mixedCredentialRiskAccepted: true`.

First live run (2026-12-11): DOGEUSDT BUY 111 @ 0.04607 (5.11 USDT), venue order
`107467826099`, acknowledged `NEW`, canceled, `executed_qty=0`, no open orders.

## NautilusTrader execution client

`scripts/run-binance-nautilus-smoke` drives the same canary through
`nautilus_trader==2.0.0rc9` instead of the raw SDK, so the engine owns the order
lifecycle (ACCEPTED/PENDING_CANCEL/CANCELED, reconciliation, hedge position ids).
The Capital module only supplies one intent and supervises the run; it never loops.

Engine notes that are not obvious from the rc9 API:

- the USD-M instrument id is `DOGEUSDT-PERP.BINANCE`, not `DOGEUSDT.BINANCE`;
- `Strategy.cancel_order` takes the `ClientOrderId`, not the `Order`;
- `BinanceExecutionClientConfig` accepts the Ed25519 PEM in `api_secret` (keys are
  auto-detected); `max_retries=0`, `use_ws_trading=False`, `proxy_url` is the
  declared USD-M route;
- the node logs account balances at INFO, so the run sets the logger to WARNING;
- a crashed or mis-cancelled node can leave an order behind, so the wrapper runs an
  independent verifier in the provider-SDK environment afterwards: it cancels by
  venue order id and reports, but never cancels, foreign open orders.

First engine run (2026-12-11): DOGEUSDT mark 0.047510, BUY 110 @ 0.046550
(5.12 USDT), venue order `107469116334`, `OrderAccepted` → `OrderPendingCancel` →
`OrderCanceled`; the independent verifier reports `VERIFIED_CANCELED`,
`openOrderCountAfter=0`.
