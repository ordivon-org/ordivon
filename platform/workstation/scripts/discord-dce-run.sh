#!/usr/bin/env bash
set -euo pipefail

DEFAULT_TOKEN_FILE="${HOME}/.config/ordivon/discord/user-token"
DCE_CLI="${ORDIVON_DCE_CLI:-${HOME}/.local/bin/DiscordChatExporter.Cli}"
DEFAULT_PROXY="http://127.0.0.1:19981"
proxy_url="${ORDIVON_DCE_PROXY:-$DEFAULT_PROXY}"

token_file=""
if [[ -n "${ORDIVON_DISCORD_TOKEN_FILE:-}" ]]; then
  token_file="$ORDIVON_DISCORD_TOKEN_FILE"
elif [[ -f "$DEFAULT_TOKEN_FILE" ]]; then
  token_file="$DEFAULT_TOKEN_FILE"
fi

if [[ -n "$token_file" ]]; then
  [[ -r "$token_file" ]] || {
    echo "Discord token file is not readable: $token_file" >&2
    exit 3
  }
  [[ -s "$token_file" ]] || {
    echo "Discord token file is empty: $token_file" >&2
    exit 4
  }
  chmod 600 "$token_file" 2>/dev/null || true
  DISCORD_TOKEN="$(cat -- "$token_file")"
  export DISCORD_TOKEN
elif [[ -n "${ORDIVON_DISCORD_USER_TOKEN:-}" ]]; then
  DISCORD_TOKEN="$ORDIVON_DISCORD_USER_TOKEN"
  export DISCORD_TOKEN
elif [[ -z "${DISCORD_TOKEN:-}" ]]; then
  echo "Discord credential is not configured for DCE" >&2
  exit 5
fi

[[ -x "$DCE_CLI" ]] || {
  echo "DiscordChatExporter.Cli is not installed/executable at: $DCE_CLI" >&2
  exit 6
}

export HTTP_PROXY="$proxy_url"
export HTTPS_PROXY="$proxy_url"
export http_proxy="$proxy_url"
export https_proxy="$proxy_url"
unset ALL_PROXY all_proxy NO_PROXY no_proxy || true

exec "$DCE_CLI" "$@"
