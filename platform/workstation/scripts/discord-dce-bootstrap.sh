#!/usr/bin/env bash
set -euo pipefail

VERSION="2.48"
BASE_URL="https://github.com/Tyrrrz/DiscordChatExporter/releases/download/${VERSION}"
ARCH="$(uname -m)"

case "$ARCH" in
  x86_64|amd64)
    ASSET="DiscordChatExporter.Cli.linux-x64.zip"
    SHA256="3e253e28ec7ea034b2201443fa84571142945299296541ecbe196ffceef8bc3c"
    ;;
  aarch64|arm64)
    ASSET="DiscordChatExporter.Cli.linux-arm64.zip"
    SHA256="02a47fc8e0192fd509fbb082aadd9322035b18feae96849699fefc424a1e3379"
    ;;
  *)
    echo "unsupported Linux architecture for pinned DCE 2.48 asset: $ARCH" >&2
    exit 2
    ;;
esac

DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
INSTALL_ROOT="${ORDIVON_DCE_INSTALL_ROOT:-${DATA_HOME}/ordivon/discord-chat-exporter}"
INSTALL_DIR="${INSTALL_ROOT}/${VERSION}"
BIN_DIR="${ORDIVON_DCE_BIN_DIR:-${HOME}/.local/bin}"
LINK_PATH="${BIN_DIR}/DiscordChatExporter.Cli"
URL="${BASE_URL}/${ASSET}"

if [[ "${1:-}" == "--print-plan" ]]; then
  python3 - "$VERSION" "$ASSET" "$SHA256" "$URL" "$INSTALL_DIR" "$LINK_PATH" <<'PY'
import json, sys
version, asset, sha256, url, install_dir, link_path = sys.argv[1:]
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-dce-bootstrap-plan",
    "version": version,
    "asset": asset,
    "sha256": sha256,
    "url": url,
    "installDir": install_dir,
    "linkPath": link_path,
}, sort_keys=True))
PY
  exit 0
fi

if [[ $# -ne 0 ]]; then
  echo "usage: discord-dce-bootstrap.sh [--print-plan]" >&2
  exit 2
fi

mkdir -p "$INSTALL_ROOT" "$BIN_DIR"

if [[ -x "$INSTALL_DIR/DiscordChatExporter.Cli" ]]; then
  existing="$("$INSTALL_DIR/DiscordChatExporter.Cli" --version 2>/dev/null || true)"
  if [[ "$existing" == "v2.48.0" ]]; then
    ln -sfn "$INSTALL_DIR/DiscordChatExporter.Cli" "$LINK_PATH"
    python3 - "$INSTALL_DIR" "$LINK_PATH" <<'PY'
import json, sys
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-dce-bootstrap",
    "version": "2.48",
    "installed": True,
    "reused": True,
    "installDir": sys.argv[1],
    "executable": sys.argv[2],
}, sort_keys=True))
PY
    exit 0
  fi
fi

tmp="$(mktemp -d "${INSTALL_ROOT}/.2.48.install.XXXXXX")"
cleanup() { rm -rf -- "$tmp"; }
trap cleanup EXIT

archive="$tmp/$ASSET"
curl -fL --retry 2 --connect-timeout 15 -o "$archive" "$URL"
actual="$(sha256sum "$archive" | awk '{print $1}')"
if [[ "$actual" != "$SHA256" ]]; then
  echo "DCE 2.48 asset checksum mismatch" >&2
  exit 3
fi

extract="$tmp/extract"
mkdir -p "$extract"
python3 -m zipfile -e "$archive" "$extract"
[[ -f "$extract/DiscordChatExporter.Cli" ]] || {
  echo "DCE archive does not contain DiscordChatExporter.Cli" >&2
  exit 4
}
chmod +x "$extract/DiscordChatExporter.Cli"
version="$("$extract/DiscordChatExporter.Cli" --version)"
[[ "$version" == "v2.48.0" ]] || {
  echo "unexpected DCE executable version: $version" >&2
  exit 5
}

rm -rf -- "$INSTALL_DIR"
mv -- "$extract" "$INSTALL_DIR"
ln -sfn "$INSTALL_DIR/DiscordChatExporter.Cli" "$LINK_PATH"
trap - EXIT
rm -rf -- "$tmp"

python3 - "$INSTALL_DIR" "$LINK_PATH" <<'PY'
import json, sys
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-dce-bootstrap",
    "version": "2.48",
    "installed": True,
    "reused": False,
    "installDir": sys.argv[1],
    "executable": sys.argv[2],
}, sort_keys=True))
PY
