# Fixed account-configuration read (default off)

The only signed operation is the existing status-only USD-M account-configuration GET. Never place raw keys, account data, or an order in this package, a Gateway tool, a Runtime proposal, or a Job. The authenticated HTTP tool accepts **no caller-selected arguments**.

1. Deliver the approved Gateway and Security builds normally. Use the same deployment of AuthZEN that validates Cloudflare-verified operator subjects. There is no authorization fallback to local bearer, trusted-root, generic execution or release privileges. The operator must recognize the original request, eligible subject, actual carrier generation and release in the existing Finance purpose policy.
2. From the reviewed Git commit, use `prepare REPO EXACT_COMMIT NEW_ABSOLUTE_RELEASE ABSOLUTE_PYTHON_3_15_1`. Prepare the generation in its final operator-controlled `/opt/ordivon/finance-observer/releases/<commit>` prefix or an isolated staged filesystem with the same namespace mapping. Install only locked official Python wheels. The immutable commit, the explicit Python and the lock select a release; they do not by themselves prove that it is running. The protected source checker uses the existing Linux go-task binary and the current Network owner's configuration/process checks. The separate installed `finance-ready binance-usdm 30` checks public route readiness without receiving any account credentials.
3. `stage-operator-files ABS_PREPARED_RELEASE NEW_ABS_STAGE ORIGINAL_REQUEST_ID CARRIER_GENERATION RESERVED_WORKSPACE_ID` writes only a new, inert staging tree, not a live installation. Use a canonical 32-hex request and generation. The rendered config includes the release selector and exact launcher digest, not a grant. Use the ordinary trusted system package mechanism to review/install those files. The generated sysusers/tmpfiles/drop-in describe the dedicated service users, bridge group and restricted Runtime directory. Do not give the Gateway user permission to connect to the account worker.
4. Only the operator who already owns the account and active read-only grant provisions the existing systemd-encrypted observer handles named in the generated worker unit, including the actual nonsecret carrier generation. The carrier must be explicitly permitted for the fixed operation. Changing generation/release conflicts with the original request rather than creating a second Job. This procedure neither creates credentials nor gives a helper access to them.
5. Confirm the Gateway uses the intended Linux PG endpoint, the operator-reserved workspace, the registered protected issuer executable, the same qualified route, and unmodified PID/UID visibility for that issuer. Start the dedicated socket through the normal approved service mechanism only after those controls pass. There is no automatic enable or activation from preparation.

At issuance the original Gateway request rechecks the Finance PEP and the physical native Attempt under the same request and operation digest. A lost receipt, previous invocation or restarted Gateway is not authority to sign again. Only a verified native prior status receipt may be reported as previous, not as current access. External policy can change after its last observation; there is no claim of an atomic external-policy/PG/venue transaction. Host administrators remain in the trusted OS boundary. Deactivating the socket/drop-in stops new operations; do not cancel or replay an already dispatched read.

**Opt-in isolated acceptance (no live probe).** From the exact source root, run
`domains/capital/tools/qualification/fixed_issuer_native/qualify` on a supported Linux
fixture host. It requires matching installed Linux PG/runner ELFs, the named
Gateway Python runtime, nspawn with delegated cgroups, PostgreSQL tools, OPA and
the release preparation prerequisites. It uses those programs, never a real DSN,
account, venue or systemd credential. The fixture creates its own detached PID1,
loopback-only Runtime and database, ephemeral encrypted material and public
verification key; tests first denial, revocation, wrong release, denied route,
one signed synthetic GET and status-only replay. Network checks and venue
transport are explicit substitutes; their success cannot authorize production.
