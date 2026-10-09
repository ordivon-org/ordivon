#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WORKSTATION_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
UV_BIN="${ORDIVON_UV_BIN:-uv}"
TOKEN_FILE="${ORDIVON_DISCORD_TOKEN_FILE:-${HOME}/.config/ordivon/discord/user-token}"
TOKEN_DIR="$(dirname -- "$TOKEN_FILE")"

umask 077
install -d -m 700 "$TOKEN_DIR"
if [[ -f "$TOKEN_FILE" ]]; then
  chmod 600 "$TOKEN_FILE" 2>/dev/null || true
fi

cd "$WORKSTATION_DIR"

if [[ "${ORDIVON_DISCORD_SKIP_SYNC:-0}" != "1" ]]; then
  "$UV_BIN" sync --group discord
fi

"$UV_BIN" run --group discord python -c   'import discord; import workstation.discord_user_provider as p; assert p.load_user_token; print("provider-import: OK; discord.py-self=" + str(discord.__version__))'

python3 - "$TOKEN_FILE" "$WORKSTATION_DIR" <<'PY'
import json
import os
import stat
import sys

token_path = sys.argv[1]
workstation_dir = sys.argv[2]
configured = os.path.isfile(token_path) and os.path.getsize(token_path) > 0
mode = None
if os.path.isfile(token_path):
    mode = oct(stat.S_IMODE(os.stat(token_path).st_mode))
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-provider-bootstrap",
    "workstationDir": workstation_dir,
    "tokenConfigured": configured,
    "tokenPath": token_path,
    "tokenMode": mode,
    "secretContentReturned": False,
}, sort_keys=True))
PY
