#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(/usr/bin/git -C "$SCRIPT_DIR" rev-parse --show-toplevel)
ROOT="$REPO_ROOT/platform/network"
FIXTURE="$ROOT/consumers/acceptance/candidate-neutral-route-fixture.py"

/usr/local/libexec/network-v2/x-reality-ready >/dev/null
/usr/bin/python3 "$FIXTURE" x-reality api.x.com --provider-loss >/dev/null
/usr/local/libexec/network-v2/x-reality-ready >/dev/null

echo x-reality-network-v2-provider-loss-fixture=PASS
