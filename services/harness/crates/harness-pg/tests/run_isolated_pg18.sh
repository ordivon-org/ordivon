#!/usr/bin/env bash
# Test-only isolated PostgreSQL18: Python legacy writer -> Rust read-only reader.
# Never opens configured Harness production PG DSN.
set -euo pipefail
# Also works from an exact source archive, not only a Git worktree.
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../../../.."
# Compare the actual packaged selector composition against the same private
# PG schema and public CLI/Store consumers. A unit test of each binary alone
# cannot catch mismatched error classes, lost replies, or unsafe fallbacks.
run_installed_consumer_tests() {
  cargo build --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --bin ordivon-harness-lease --bin ordivon-harness-journal --bin ordivon-harness-status
  lease_bin="$(realpath "${CARGO_TARGET_DIR:-$PWD/services/harness/target}/debug/ordivon-harness-lease")"
  journal_bin="$(realpath "${CARGO_TARGET_DIR:-$PWD/services/harness/target}/debug/ordivon-harness-journal")"
  status_bin="$(realpath "${CARGO_TARGET_DIR:-$PWD/services/harness/target}/debug/ordivon-harness-status")"
  (
    cd services/harness
    export HARNESS_PG_TEST_DSN="$1" HARNESS_NATIVE_LEASE_TEST_BIN="$lease_bin"
    export HARNESS_NATIVE_JOURNAL_TEST_BIN="$journal_bin" HARNESS_NATIVE_STATUS_TEST_BIN="$status_bin"
    for selector in LEASE BIRTH CAS; do
      export "ORDIVON_HARNESS_NATIVE_${selector}_BIN=$lease_bin"
    done
    for selector in STATUS TOOL_FENCE ISSUED_TOOLS PROVIDER TOOL_SELECTION; do
      export "ORDIVON_HARNESS_NATIVE_${selector}_BIN=$status_bin"
    done
    for selector in JOURNAL PROGRESS; do
      export "ORDIVON_HARNESS_NATIVE_${selector}_BIN=$journal_bin"
    done
    uv run --offline --locked python -m pytest -q -ra -m 'not node_qualification' \
      tests/test_postgres_harness_store.py tests/test_postgres_harness_finalization.py tests/test_postgres_harness_continuity.py tests/test_postgres_harness_history.py tests/test_gateway_cli_consumer.py \
      tests/test_r2_turn_projection_kernel.py tests/test_turn_evidence_transition.py \
      tests/test_r2_provider_lifecycle_port.py \
      tests/test_workspace_claim_cli.py tests/test_workspace_claim_run_birth.py \
      tests/test_legacy_workspace_claim_reentry_pg.py
  )
}

migration=0
case "${1:-}" in
  "") [[ $# -eq 0 ]] ;;
  --migration) [[ $# -eq 1 ]]; migration=1 ;;
  --pg-consumers)
    [[ $# -eq 1 ]]
    : "${HARNESS_PG_TEST_DSN:?requires a disposable PostgreSQL fixture DSN}"
    run_installed_consumer_tests "$HARNESS_PG_TEST_DSN"
    exit 0
    ;;
  *) echo "usage: $0 [--migration|--pg-consumers]" >&2; exit 2 ;;
esac
if [[ "$migration" == 1 ]]; then
  export HARNESS_PG_NATIVE_LEASE=1 HARNESS_PG_NATIVE_WRITER=1
  export HARNESS_CONSUMER_FALSIFY_CONTRACT=1 HARNESS_WRITER_CONTRACT_FALSIFY=1
  export HARNESS_B_BOUND_PG_DOMAIN=1 HARNESS_B_TYPED_TOOL_HEAD=1
  export HARNESS_PG_NATIVE_BIRTH=1 HARNESS_PG_NATIVE_BUDGET=1
fi
for tool in initdb pg_ctl psql runuser cargo uv python3; do
  command -v "$tool" >/dev/null || { echo "missing $tool" >&2; exit 2; }
done
if [[ "$(id -u)" -ne 0 ]]; then
  echo "isolated PG18 test requires root to run private postgres UID" >&2
  exit 2
fi
ROOT="$(mktemp -d /tmp/ordivon-harness-pg18-rust-a-XXXXXXXX)"
start_attempted=0
cleanup() {
  local original_rc=$1 status_rc=0
  if [[ "$start_attempted" == 1 ]]; then
    # A failed start can still leave a postmaster. Only remove this private
    # cluster after native status confirms it is stopped (pg_ctl status=3).
    runuser -u postgres -- pg_ctl -D "$ROOT/data" status >/dev/null || status_rc=$?
    if [[ "$status_rc" == 0 ]]; then
      if ! runuser -u postgres -- pg_ctl -D "$ROOT/data" -m immediate -w stop >/dev/null; then
        echo "PG fixture stop failed; preserving $ROOT" >&2
        exit 1
      fi
      status_rc=0
      runuser -u postgres -- pg_ctl -D "$ROOT/data" status >/dev/null || status_rc=$?
    fi
    if [[ "$status_rc" != 3 ]]; then
      echo "PG fixture stop not confirmed; preserving $ROOT" >&2
      exit 1
    fi
  fi
  rm -rf -- "$ROOT"
  exit "$original_rc"
}
trap 'cleanup "$?"' EXIT
chmod 700 "$ROOT"
chown postgres:postgres "$ROOT"
runuser -u postgres -- initdb -D "$ROOT/data" -U postgres -A trust --no-instructions > "$ROOT/initdb.log"
start_attempted=1
runuser -u postgres -- pg_ctl -D "$ROOT/data" -o "-k $ROOT -p 59433 -h ''" -l "$ROOT/server.log" -w start
writer_dsn="host=$ROOT port=59433 dbname=postgres user=postgres connect_timeout=5"
psql "$writer_dsn" -v ON_ERROR_STOP=1 -c 'CREATE ROLE rust_readonly LOGIN'
export HARNESS_RUST_TEST_PG_DSN="$writer_dsn"
export HARNESS_RUST_TEST_SCHEMA="hpg_rust_isolated_a_$(date +%s)"
export HARNESS_RUST_TEST_FIXTURE_PATH="$ROOT/fixture.json"
uv run --project services/harness --offline --locked python services/harness/crates/harness-pg/tests/fixture_python_store.py
psql "$writer_dsn" -v ON_ERROR_STOP=1 -c "GRANT USAGE ON SCHEMA $HARNESS_RUST_TEST_SCHEMA TO rust_readonly; GRANT SELECT ON ALL TABLES IN SCHEMA $HARNESS_RUST_TEST_SCHEMA TO rust_readonly;"
for item in 'valid:HARNESS_RUST_TEST_RUN_ID' 'corrupt:HARNESS_RUST_TEST_CORRUPT_RUN_ID' 'bad_revision:HARNESS_RUST_TEST_BAD_REVISION_RUN_ID' 'bad_edge:HARNESS_RUST_TEST_BAD_EDGE_RUN_ID' 'deep:HARNESS_RUST_TEST_DEEP_RUN_ID' 'legacy_boolean:HARNESS_RUST_TEST_LEGACY_BOOLEAN_RUN_ID' 'legacy_bad_edge:HARNESS_RUST_TEST_LEGACY_BAD_EDGE_RUN_ID' 'unknown:HARNESS_RUST_TEST_UNKNOWN_RUN_ID'; do
  IFS=: read -r key variable <<< "$item"
  value="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/fixture.json" "$key")"
  printf -v "$variable" '%s' "$value"
  export "$variable"
done
export HARNESS_RUST_TEST_PG_DSN="host=$ROOT port=59433 dbname=postgres user=rust_readonly connect_timeout=5"
cargo test --manifest-path services/harness/Cargo.toml --locked --offline \
  -p ordivon-harness-pg --test pg_live -- --ignored --nocapture
psql "$HARNESS_RUST_TEST_PG_DSN" -Atc "SELECT has_table_privilege(current_user,'$HARNESS_RUST_TEST_SCHEMA.run_events','INSERT'),has_table_privilege(current_user,'$HARNESS_RUST_TEST_SCHEMA.runs','UPDATE')" \
  | grep -Fx 'f|f'
echo 'PG18_PYTHON_WRITE_RUST_READ_ALL_FAIL_CLOSED_PASS'
if [[ "${HARNESS_CONSUMER_FALSIFY_CONTRACT:-}" == 1 ]]; then
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/rust-migration/consumer-acceptance/make_invalid_contract_fixture.py
  export HARNESS_RUST_TEST_INVALID_CONTRACT_CASES="$(python3 -c \
    'import json,sys;cases=json.load(open(sys.argv[1]))["invalid_contract_cases"];print(chr(10).join(k+"|"+v for k,v in sorted(cases.items())))' "$ROOT/fixture.json")"
  export HARNESS_RUST_TEST_VALID_CONTRACT_CASES="$(python3 -c \
    'import json,sys;cases=json.load(open(sys.argv[1]))["positive_contract_cases"];print(chr(10).join(k+"|"+v for k,v in sorted(cases.items())))' "$ROOT/fixture.json")"
  cargo test --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test contract_semantic_falsifier -- --ignored --nocapture
fi

# Test-only contribution to the existing A-owned PG v1 Store/Lease port.
# This uses the SAME disposable PostgreSQL18 cluster and Python Store schema.
if [[ "${HARNESS_PG_NATIVE_LEASE:-}" == 1 ]]; then
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/crates/harness-pg/tests/lease_python_store.py prepare
  export HARNESS_RUST_TEST_PG_READONLY_DSN="$HARNESS_RUST_TEST_PG_DSN"
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" cargo test \
    --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_lease_live native_run_lease_owner_race_revision_expiry_cross_language -- --ignored --nocapture
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/crates/harness-pg/tests/lease_python_store.py verify
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" cargo test \
    --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_lease_live python_journal_consumed_rust_native_lease_then_rust_replay -- --ignored --nocapture
  echo 'PG18_RUST_LEASE_PYTHON_JOURNAL_CROSS_CONSUMER_PASS'
fi

# Optional real PG18 source->Rust native Event Writer->Python legacy reader.
if [[ "$(printenv HARNESS_PG_NATIVE_WRITER || true)" == 1 ]]; then
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python     services/harness/crates/harness-pg/tests/journal_writer_python_store.py prepare
  export HARNESS_RUST_TEST_PG_READONLY_DSN="$HARNESS_RUST_TEST_PG_DSN"
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" cargo test     --manifest-path services/harness/Cargo.toml --locked --offline     -p ordivon-harness-pg --test pg_writer_live -- --ignored --nocapture --test-threads=1
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python     services/harness/crates/harness-pg/tests/journal_writer_python_store.py verify
  echo PG18_NATIVE_RUST_WRITER_PYTHON_STORE_INTEROP_PASS
fi
# B consumer extension: reuse this SAME disposable A-owned PG instance.
# Opt-in only: no second PG bootstrap, Schema owner, writer, or Tool effect.
if [[ "${HARNESS_B_BOUND_PG_DOMAIN:-}" == 1 ]]; then
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/rust-migration/b-loop-probe/tests/pg_domain_python_store.py
  cargo test --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-loop-b-probe --test pg_domain_readback -- --ignored --nocapture
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/rust-migration/b-loop-probe/tests/pg_provider_v4_python_store.py
  # The native Writer test uses the same PG source fixtures but requires
  # a separate test-authorized writer DSN; all Provider reads still use
  # rust_readonly. No physical Provider/Runtime requests are sent.
  HARNESS_RUST_TEST_PG_WRITER_DSN="$writer_dsn" \
    cargo test --manifest-path services/harness/Cargo.toml --locked --offline \
      -p ordivon-harness-loop-b-probe --test pg_provider_head -- --ignored --nocapture
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/rust-migration/b-loop-probe/tests/pg_provider_v4_python_store.py verify-native
fi

# Independent optional Writer semantic gate falsification, not production.
if [[ "$(printenv HARNESS_WRITER_CONTRACT_FALSIFY || true)" == 1 ]]; then
  if [[ "$(printenv HARNESS_CONSUMER_FALSIFY_CONTRACT || true)" != 1 ]]; then
    echo "Writer Contract falsifier requires Python-invalid Contract corpus" >&2
    exit 2
  fi
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" cargo test \
    --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_writer_contract_gate \
    -- --ignored --nocapture
fi


# B typed Tool consumer reuses A's ONE disposable PG18, Python Source producer,
# and SELECT-only Rust role. Cannot grant any Runtime execution.
if [[ "$(printenv HARNESS_B_TYPED_TOOL_HEAD || true)" == 1 ]]; then
  if [[ "$(printenv HARNESS_B_BOUND_PG_DOMAIN || true)" != 1 ]]; then
    echo "Typed Tool consumer requires B's existing PG source fixture" >&2
    exit 2
  fi
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run     --project services/harness --offline --locked python     services/harness/rust-migration/b-loop-probe/tests/pg_tool_head_python_store.py
  cargo test --manifest-path services/harness/Cargo.toml --locked --offline     -p ordivon-harness-loop-b-probe --test pg_tool_head     -- --ignored --nocapture
  HARNESS_RUST_TEST_PG_WRITER_DSN="$writer_dsn" cargo test \
    --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_terminal_source -- --ignored --nocapture
fi


# Existing private PG fixture: native Run birth and independent Python readback.
if [[ "${HARNESS_PG_NATIVE_BIRTH:-}" == 1 ]]; then
  export HARNESS_RUST_TEST_PG_READONLY_DSN="$HARNESS_RUST_TEST_PG_DSN"
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" cargo test --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_birth_live -- --ignored --nocapture
  HARNESS_RUST_TEST_PG_DSN="$writer_dsn" uv run --project services/harness --offline --locked python \
    services/harness/crates/harness-pg/tests/birth_python_verify.py
fi

# Compare native budget recovery with two public Python Resume requests in the
# same disposable PG18 cluster. Only the separate scratch schema is written.
if [[ "${HARNESS_PG_NATIVE_BUDGET:-}" == 1 ]]; then
  export HARNESS_RUST_BUDGET_SCHEMA="hpg_rust_budget_$(date +%s)"
  export HARNESS_RUST_BUDGET_FIXTURE="$ROOT/budget-fixture.json"
  HARNESS_RUST_BUDGET_WRITER_DSN="$writer_dsn" PYTHONPATH="$PWD/services/harness" \
    uv run --project services/harness --offline --locked python \
      services/harness/crates/harness-pg/tests/budget_recovery_python_store.py
  psql "$writer_dsn" -v ON_ERROR_STOP=1 -c "GRANT USAGE ON SCHEMA $HARNESS_RUST_BUDGET_SCHEMA TO rust_readonly; GRANT SELECT ON ALL TABLES IN SCHEMA $HARNESS_RUST_BUDGET_SCHEMA TO rust_readonly;"
  HARNESS_RUST_BUDGET_READER_DSN="$HARNESS_RUST_TEST_PG_DSN" cargo test \
    --manifest-path services/harness/Cargo.toml --locked --offline \
    -p ordivon-harness-pg --test pg_budget_recovery -- --ignored --nocapture
fi

# Exercise the current independent CLI against the very same disposable PG.
# Only the Gateway reply is simulated in this layer; never use a live endpoint.
if [[ "$migration" == 1 ]]; then
  run_installed_consumer_tests "$writer_dsn"
fi
