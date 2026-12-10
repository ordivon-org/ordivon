#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
mise exec node@26.12.1 -- node "$root/test/browser-e2e.ts"
