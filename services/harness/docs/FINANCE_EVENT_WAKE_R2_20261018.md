# Finance event wake R2 — real Codex, DeepSeek and Temporal qualification (2026-10-18)

**Scope:** Evidence first, no live trading. This documents actual transient test jobs, not a production bot deployment or an authorized order policy.

## SEE / observed current interfaces

- Capital live exchange observation and closed-4h Kline review event source were already shipped in source R1 at commit `e7f1af9a217969ed40204e884f8d275f2d5b9474`. `services/harness/scripts/finance_price_plan_wakeup.py` prepares immutable, review-only wake proposals.
- Installed CC Switch has multiple DeepSeek provider definitions for Codex, but the selected provider was `default`; the Claude CC Switch app was also at `default`. Provider inventory is **not** proof that a CC-routed Harness call is live. The successful native Harness DeepSeek tests below used the existing root-private `DeepSeekSettings.from_secret_file()` and Network v2 provider proxy, **not** a CC Switch provider toggle.
- The owner-native Harness DeepSeek setting already requests `deepseek-flash`, which DeepSeek official documentation says resolves to V4.1-Flash. The old `deepseek-v4-flash` alias temporarily routes to V4.1-Flash. Official evidence: https://api-docs.deepseek.com/quick_start/agent_integrations/ and https://api-docs.deepseek.com/news/news260910/.
- Previous SOXLUSD-M `wss://fstream.binance.com/ws/soxlusdt@markPrice@1s` connection produced no event within the bounded probe. WebSocket **receipt and recovery are not yet qualified**, although official REST Kline reads were proven.

## CHECK / native provider tests

| Case | Real evidence | Result |
| --- | --- | --- |
| Codex inherited user config/MCP | Runtime job `job-01a14ee3-e02a-7fc0-8d74-a308d39ce200` | Exit code 124 after 75 s; model refresh and remote MCP retry, no model answer |
| Codex isolated no-Tool | Runtime job `job-01a14eec-e73b-7de2-9cab-48028500c1d3` | PASS: `--ignore-user-config --ephemeral --sandbox read-only`, Network v2 proxy `127.0.0.1:19982`, CLI returned expected marker, exit 0 |
| Native Harness legacy model alias | Runtime job `job-01a14eeb-7f73-70e2-833e-10623424757b` | PASS: `deepseek-v4-flash`, real modelCalls=1, toolCalls=0, candidate_completed, terminal receipt |
| Native Harness canonical model CLI | Runtime job `job-01a14ef1-58f6-7d82-b693-0fd649667234` | PASS: `deepseek-flash`, real modelCalls=1, candidate_completed, terminal receipt, no Tool grant |
| Real Binance Kline → review wake proposal | Runtime job `job-01a14eef-792d-7d51-a789-18b796fb0008` | PASS: completed 4h closes 92.10→92.63, dynamically generated **demonstration-only** crossing level 92.365, deterministic same event/same UUIDv7 wake, no dispatch or order |
| Real Temporal duplicate-id test | Runtime job `job-01a14ef4-8ddf-7162-afcd-f34f91c4cbd4` | PASS: first accepted, same-ID duplicate reused existing workflow, post-terminal duplicate rejected, zero financial actions |
| Real Temporal → Harness CLI → DeepSeek canonical | Runtime job `job-01a14efb-07d4-7f30-965d-4085e62ff1ad` | PASS: one transient Temporal workflow invoked one real native Harness Run, 1 model call, `candidate_completed`, terminal receipt, duplicate reused same Workflow ID and terminal replay denied, 0 Tool grants/orders |

Note: A first transient Temporal smoke using a synchronous activity failed for lack of a configured thread executor; the next unsandboxed, no-effect isolated smoke qualified the real Temporal duplicate contract. A first integrated smoke similarly failed before execution due to synchronous Activity configuration; the final asynchronous Activity run passed. The unsandboxed Temporal workflow runner was used for **transient trusted-local smoke only** and is not proposed for the live Finance worker.

## CHOOSE / current usable minimal approach

1. Keep only public official Kline/mark REST source as the near-term observation owner; investigate WebSocket receive/recovery before promoting it to production primary source.
2. Keep immutable `planDigest | symbol | timeframe | closed-candle` event identity and deterministic UUIDv7. Use Temporal Workflows for durable dedup/admission. Same identity does not permit duplicate financial orders, and does not itself grant order authority.
3. Prefer `deepseek-flash` for the cheap current no-Tool Harness review; keep Codex available through isolated no-user-config read-only startup. Neither model is an unbounded trader; reviewed plan plus current exchange-native account state are required for any later domain action.
4. Separate `source SHIPPED` from `transient integrated smoke PASS` from `permanent monitoring bot DEPLOYED`. Only the first two are qualified. No current live owner Worker dispatch, no live account reconciliation-at-trigger, and no executable exchange order effects were qualified here.

## Remaining natural-owner work (small pieces only)

- **Capital/Network:** qualify SOXLUSDT WS event receipt or stick to REST polling; detect stale source and reconnect/REST fallbacks.
- **Harness/Agent Automation:** bind a permanent exact Plan/Agent/Workflow declaration (no new general control plane); register a long-lived worker using approved durable notification/session identity; send event once and independently verify actual Provider Run and end-to-end wake on restart.
- **Finance:** refresh signed account Position V3, standard and Algo orders at every wake; freeze only reviewed prices/horizon/quantity/execution semantics. Owner accepts full loss of the current trade but has **not** authorized unstated additions of leverage or new capital.
- **Independent Reviewer:** verify 2 identical events do not cause 2 real orders; stale or offline Kline cannot wake; crash during Provider call preserves UNKNOWN and re-entry identity; potential production execution subject to external effect reconciliation and explicit owner order intent.

No new Work, Controller, provider credentials or production timers were created by these transient tests; existing Finance Topic is the coordination owner.


## R3 — Codex MCP minimization and DeepSeek canonical-name repair (2026-10-18)

- Owner instruction: keep **only Ordivon MCP** in Codex and normalize DeepSeek V4.1 Flash naming, preserving Codex account and existing financial constraints.
- Exact Codex user configuration `/root/.codex/config.toml` originally registered `figma`, `openaiDeveloperDocs`, `ordivonGateway`, and `rea`. A private mode-0600 backup exists at `/root/.codex/config.toml.backup-finance-mcp-20261018`.
- The **native** `codex mcp remove` command removed only `figma`, `openaiDeveloperDocs`, and `rea`. The TOML before/after semantic diff proved every non-MCP configuration entry and the complete `ordivonGateway` configuration were unchanged. `codex mcp list` now lists only `ordivonGateway`. Evidence Runtime job `job-01a14f03-bb27-7f83-a777-06916fc830fb`.
- Re-ran the **normal** Codex user configuration with default installed account and Network v2 Codex egress proxy, no `--ignore-user-config`: genuine model response `FINANCE_CODEX_ORDIVON_ONLY_OK`, process exit 0, Runtime job `job-01a14f04-aa9b-7f22-83eb-d2f0c89f1990`. Output had no terminal punctuation; an earlier expected-marker grep included a period and incorrectly printed `RESPONSE_MARKER=0` although the complete output clearly contained the expected text. Retain process exit + stdout as proof, not the faulty grep.
- **Remaining**: Codex `ordivonGateway` shows `Not logged in` in `codex mcp list`; on startup its remote MCP transport still logs errors. `https://gateway-mcp.ordivon.com/mcp` returns HTTP 401 on direct/no-proxy HEAD; requests through Network v2 Codex `:19982` and model-provider `:19881` report TLS/curl error 35 (different network policies). Internal owner service `ordivon-gateway.service` is active at `127.0.0.1:8899`, and a no-auth HEAD returned 403; do not bypass authentication or silently repoint user MCP URL to internal-only privileged surface. Operator-approved OAuth `codex mcp login ordivonGateway` and network route qualification remain separately required for functional Gateway Tool calls. 'Only one registered MCP' != 'Gateway authenticated/usable'.
- DeepSeek official announcement/docs: model `deepseek-flash` is V4.1 Flash (current API docs serve V4.1-Flash-1017); `deepseek-v4-flash` remains a **temporary** old alias. Root-private `deepseek.json` already stored `deepseek-flash`. New secrets written by `configure_deepseek_api.py` now normalize only obsolete V4 Flash alias to canonical `deepseek-flash`, while leaving historic file reads, immutable Run Contracts and the distinct `deepseek-v4-pro` selection compatible. Relevant official reference https://api-docs.deepseek.com/quick_start/agent_integrations/.
- TDD: `tests/test_configure_deepseek_api.py` demonstrated RED for missing alias canonicalization then GREEN after implementation, 8/8 config tests, `test_deepseek_mixed_turn.py` passed; Ruff PASS (Runtime job `job-01a14f09-7856-7d40-81f9-03bd8d27ff5a`). Existing native Harness `deepseek-flash` live no-Tool Provider run was verified in prior R2, no need to alter private credential bytes.
- No trading orders, transfers, withdrawals, credential disclosures, new MCP services, controller/work proliferation or production financial automation in this repair.
