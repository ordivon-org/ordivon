#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  discord-provider-install-token.sh --from <path|-> [--target <path>]

Copies a Discord user token into the provider's local credential file without
printing the credential. Use --from - to read the token from stdin.
EOF
}

source_path=""
target_path="${ORDIVON_DISCORD_TOKEN_FILE:-${HOME}/.config/ordivon/discord/user-token}"

while (($#)); do
  case "$1" in
    --from)
      [[ $# -ge 2 ]] || { echo "--from requires a value" >&2; exit 2; }
      source_path="$2"
      shift 2
      ;;
    --target)
      [[ $# -ge 2 ]] || { echo "--target requires a value" >&2; exit 2; }
      target_path="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

[[ -n "$source_path" ]] || { echo "--from is required" >&2; exit 2; }

target_dir="$(dirname -- "$target_path")"
umask 077
install -d -m 700 "$target_dir"

tmp="$(mktemp "${target_path}.tmp.XXXXXX")"
cleanup() { rm -f -- "$tmp"; }
trap cleanup EXIT

if [[ "$source_path" == "-" ]]; then
  cat >"$tmp"
else
  [[ -f "$source_path" ]] || { echo "credential source is not a file: $source_path" >&2; exit 3; }
  cat -- "$source_path" >"$tmp"
fi

if [[ ! -s "$tmp" ]]; then
  echo "credential source is empty" >&2
  exit 4
fi

chmod 600 "$tmp"
mv -f -- "$tmp" "$target_path"
trap - EXIT

python3 - "$target_path" <<'PY'
import json
import os
import stat
import sys

path = sys.argv[1]
mode = stat.S_IMODE(os.stat(path).st_mode)
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-provider-token-install",
    "configured": True,
    "targetPath": path,
    "mode": oct(mode),
    "secretContentReturned": False,
}, sort_keys=True))
PY
