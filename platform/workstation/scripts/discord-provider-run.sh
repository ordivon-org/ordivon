#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WORKSTATION_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
UV_BIN="${ORDIVON_UV_BIN:-uv}"
DEFAULT_TOKEN_FILE="${HOME}/.config/ordivon/discord/user-token"
DEFAULT_PROXY="http://127.0.0.1:19981"

token_file=""
proxy_url="${ORDIVON_DISCORD_PROXY:-$DEFAULT_PROXY}"
provider_args=()

while (($#)); do
  case "$1" in
    --token-file)
      [[ $# -ge 2 ]] || { echo "--token-file requires a path" >&2; exit 2; }
      token_file="$2"
      shift 2
      ;;
    --proxy)
      [[ $# -ge 2 ]] || { echo "--proxy requires a URL" >&2; exit 2; }
      proxy_url="$2"
      shift 2
      ;;
    --)
      shift
      provider_args+=("$@")
      break
      ;;
    *)
      provider_args+=("$1")
      shift
      ;;
  esac
done

(("${#provider_args[@]}" > 0)) || {
  echo "provider command is required (for example: status, guilds, messages ...)" >&2
  exit 2
}

if [[ -z "$token_file" && -n "${ORDIVON_DISCORD_TOKEN_FILE:-}" ]]; then
  token_file="$ORDIVON_DISCORD_TOKEN_FILE"
fi
if [[ -z "$token_file" && -f "$DEFAULT_TOKEN_FILE" ]]; then
  token_file="$DEFAULT_TOKEN_FILE"
fi

cd "$WORKSTATION_DIR"

if [[ -n "$token_file" ]]; then
  [[ -r "$token_file" ]] || { echo "Discord token file is not readable: $token_file" >&2; exit 3; }
  [[ -s "$token_file" ]] || { echo "Discord token file is empty: $token_file" >&2; exit 4; }
  chmod 600 "$token_file" 2>/dev/null || true
  unset ORDIVON_DISCORD_USER_TOKEN || true
  export ORDIVON_DISCORD_TOKEN_FILE="$token_file"
  exec "$UV_BIN" run --group discord python -m workstation.discord_user_provider     --token-file "$token_file" --proxy "$proxy_url" "${provider_args[@]}"
fi

if [[ -n "${ORDIVON_DISCORD_USER_TOKEN:-}" ]]; then
  exec "$UV_BIN" run --group discord python -m workstation.discord_user_provider     --proxy "$proxy_url" "${provider_args[@]}"
fi

echo "Discord credential is not configured. Install a token file with discord-provider-install-token.sh or set ORDIVON_DISCORD_USER_TOKEN." >&2
exit 5
