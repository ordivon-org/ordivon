#!/bin/bash
set -euo pipefail

# The fourth argument is the independently reviewed Host Git tree OID.
# Preparing without activating is intentionally available ONLY with that
# tree pin: a candidate Git commit alone can be an unrelated Merge Queue SHA.
if [ "$#" -lt 3 ] || [ "$#" -gt 5 ] ||
   { [ "$#" -eq 5 ] && [ "$5" != "--prepare-only" ]; }; then
  echo "usage: install_release.sh <repo> <commit> <prefix> [expected_host_tree_oid] [--prepare-only]" >&2
  exit 2
fi

REPO=$1
COMMIT=$2
PREFIX=$3
EXPECTED_HOST_TREE=${4:-}
PREPARE_ONLY=false
if [ "$#" -eq 5 ]; then
  PREPARE_ONLY=true
fi
UV=${ORDIVON_HOST_V2_RELEASE_UV:-}
PYTHON_INSTALL_DIR=${ORDIVON_HOST_V2_PYTHON_INSTALL_DIR:-$PREFIX/python}
SOURCE_SUBTREE="services/host"
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

case "$COMMIT" in
  *[!0-9a-f]*|'') echo "commit must be lowercase hexadecimal" >&2; exit 2 ;;
esac

RESOLVED=$(git -C "$REPO" rev-parse --verify "$COMMIT^{commit}")
if [ "$RESOLVED" != "$COMMIT" ]; then
  echo "commit must be the full resolved Git SHA" >&2
  exit 2
fi

if ! git -C "$REPO" cat-file -e "$COMMIT:$SOURCE_SUBTREE/pyproject.toml" 2>/dev/null; then
  echo "release source must contain services/host/pyproject.toml" >&2
  exit 2
fi

# An exact commit alone can name a different adjacent Merge Queue PR.
# If an independently reviewed Host tree identity is available, verify
# native Git tree OID before creating directories or invoking tools.
if [[ "$#" -ge 4 ]]; then
  case "$EXPECTED_HOST_TREE" in
    ''|*[!0-9a-f]*) echo "expected host tree must be a nonempty lowercase Git object ID" >&2; exit 2 ;;
  esac
  ACTUAL_HOST_TREE=$(git -C "$REPO" rev-parse --verify "$COMMIT:$SOURCE_SUBTREE")
  if [[ "$ACTUAL_HOST_TREE" != "$EXPECTED_HOST_TREE" ]]; then
    echo "release Host source tree differs from expected reviewed tree" >&2
    exit 2
  fi
fi

# Serialize cooperating installers on the physical prefix, including
# same-commit replay and publication of the serving pointer.
mkdir -p "$PREFIX"
exec 9>"$PREFIX/.release-install.lock"
flock -x -w 120 -E 75 9
mkdir -p "$PREFIX/releases"
RELEASE="$PREFIX/releases/$COMMIT"
if [ ! -d "$RELEASE" ]; then
  TMP="$PREFIX/releases/.tmp-$COMMIT-$$"
  trap 'rm -rf "$TMP"' EXIT
  mkdir -p "$TMP"
  git -C "$REPO" archive "$COMMIT" "$SOURCE_SUBTREE" | tar -x --strip-components=2 -C "$TMP"
  mv "$TMP" "$RELEASE"
  trap - EXIT
fi

# Existing release directories can outlive the Git branch which produced them.
# Never trust a directory solely because it is named after a real commit:
# use Git's native blob identities to reject post-archive source drift before
# resolving dependencies, changing the active symlink or touching a service.
# Native Git identity plus complete physical source path inventory.
# The verifier runs from the trusted installer checkout, not the release
# directory whose contents are being qualified.
/usr/bin/python3 "$SCRIPT_DIR/verify_release_source.py" "$REPO" "$COMMIT" "$RELEASE"

# Immutable release's mise.toml owns both Python and uv tool versions.
# Keep the interpreter outside protected user homes so the systemd DynamicUser can
# execute the release-local venv while ProtectHome remains enabled.
/usr/bin/python3 "$SCRIPT_DIR/verify_tool_surface.py" \
  "$RELEASE/mcp-surface.json" \
  "$RELEASE/pyproject.toml" \
  "$PREFIX/current/mcp-surface.json"

if [ ! -f "$RELEASE/.python-version" ]; then
  echo "release is missing .python-version" >&2
  exit 2
fi
PYTHON_REQUEST=$(tr -d '\r\n' < "$RELEASE/.python-version")
if [ -z "$PYTHON_REQUEST" ]; then
  echo ".python-version must contain one Python request" >&2
  exit 2
fi

# Resolve tools only after Git has proved the immutable release source.
MISE_BIN=${MISE_BIN:-/usr/bin/mise}
[[ -f "$RELEASE/mise.toml" ]] || {
  echo "release missing mise.toml for owner-pinned tools" >&2
  exit 2
}
if [[ -z "$UV" ]]; then
  UV=$(cd "$RELEASE" && "$MISE_BIN" which uv)
fi
[[ -x "$UV" ]] || { echo "release-selected uv is not executable: $UV" >&2; exit 127; }
UV_REQUEST=$(/usr/bin/python3 -c 'import re,sys,tomllib; v=tomllib.load(open(sys.argv[1],"rb"))["tools"]["uv"]; assert isinstance(v,str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",v), "release uv must be an exact version"; print(v)' "$RELEASE/mise.toml")
read -r UV_NAME UV_VERSION _ <<< "$("$UV" --version)"
[[ "$UV_NAME" == uv && "$UV_VERSION" == "$UV_REQUEST" ]] || {
  echo "release uv differs from mise.toml" >&2; exit 2;
}

# Keep interpreter bytes in a service-readable prefix. A mismatch
# between .python-version and the release's mise pin fails before publication.
# An already-serving release may be verified, not rebuilt in place.
# Resolve physical identity so an alternate spelling of the prefix cannot
# accidentally turn a replay into a write to the active environment.
ACTIVE_REPLAY=false
if [[ -e "$PREFIX/current" && "$RELEASE" -ef "$PREFIX/current" ]]; then
  ACTIVE_REPLAY=true
  [[ -d "$PYTHON_INSTALL_DIR" && -x "$RELEASE/.venv/bin/python" ]] || {
    echo "active release environment is incomplete; prepare a separate release" >&2
    exit 2
  }
else
  (umask 022; mkdir -p "$PYTHON_INSTALL_DIR")
fi
PYTHON_INSTALL_DIR=$(cd "$PYTHON_INSTALL_DIR" && pwd -P)
if [[ "$ACTIVE_REPLAY" != true ]]; then
  # Reuse existing tool generations. Only a new generation may be installed
  # or have its permissions normalized, never the shared Python prefix.
  if ! GENERATION=$(cd "$RELEASE" && MISE_DATA_DIR="$PYTHON_INSTALL_DIR" "$MISE_BIN" where python) ||
     [[ ! -d "$GENERATION" ]]; then
    (umask 022; cd "$RELEASE" && MISE_DATA_DIR="$PYTHON_INSTALL_DIR" "$MISE_BIN" install "python@$PYTHON_REQUEST")
    GENERATION=$(cd "$RELEASE" && MISE_DATA_DIR="$PYTHON_INSTALL_DIR" "$MISE_BIN" where python)
    GENERATION=$(cd "$GENERATION" && pwd -P)
    [[ "$GENERATION" == "$PYTHON_INSTALL_DIR/"* ]] || {
      echo "installed Python generation is outside its native prefix" >&2
      exit 2
    }
    chmod -R a+rX "$GENERATION"
  fi
fi
PYTHON=$(cd "$RELEASE" && MISE_DATA_DIR="$PYTHON_INSTALL_DIR" "$MISE_BIN" which python)
[[ -x "$PYTHON" ]] || { echo "release Python is not executable: $PYTHON" >&2; exit 127; }
ACTUAL_PYTHON=$("$PYTHON" -c 'import platform; print(platform.python_version())')
[[ "$ACTUAL_PYTHON" == "$PYTHON_REQUEST" ]] || {
  echo "release mise Python differs from .python-version" >&2
  exit 2
}
# The lock file belongs to the immutable Git release. The venv belongs to that release too.
if [[ "$ACTIVE_REPLAY" == true || -e "$RELEASE/.venv" || -L "$RELEASE/.venv" ]]; then
  # Prepared generations are immutable too. A failed/partial environment
  # requires explicit repair or a separate generation, not an implicit rebuild.
  [[ -d "$RELEASE/.venv" && ! -L "$RELEASE/.venv" && -x "$RELEASE/.venv/bin/python" ]] || {
    echo "prepared release environment is incomplete; repair outside activation" >&2
    exit 2
  }
  UV_PYTHON_INSTALL_DIR="$PYTHON_INSTALL_DIR" "$UV" sync --check --locked --no-editable --no-dev --python "$PYTHON" --project "$RELEASE"
else
  # Normalize source permissions before installation. Install a non-editable
  # package so serving imports resolve within the release-local environment.
  chmod -R a+rX "$RELEASE"
  # A release environment must not share writable inodes with uv's cache.
  # Explicit copy also avoids filesystem-dependent clone-to-hardlink fallback.
  UV_PYTHON_INSTALL_DIR="$PYTHON_INSTALL_DIR" "$UV" sync --locked --link-mode copy --no-editable --no-dev --python "$PYTHON" --project "$RELEASE"
  chmod -R a+rX "$RELEASE/.venv"
fi

# Qualify the frozen release with the official MCP SDK before activation:
# tool names alone cannot detect state or pagination argument drift.
PYTHONDONTWRITEBYTECODE=1 "$RELEASE/.venv/bin/python" "$RELEASE/packaging/verify_release.py"

# Build, lock and source-verify the complete candidate before changing any
# serving symlink. Ordinary software upgrades preserve existing identity,
# routes and authorization; verify actual consumers after restart. Changes
# to those boundaries require independent qualification of the affected
# consumers and native Security grants. Preparation never authorizes activation.
if [ "$PREPARE_ONLY" = true ]; then
  printf 'prepared_release=%s\n' "$COMMIT"
  printf 'prepared_host_tree=%s\n' "$EXPECTED_HOST_TREE"
  printf 'prepared_dir=%s\n' "$RELEASE"
  printf 'activation=NOT_PERFORMED\n'
  exit 0
fi

if [[ "$ACTIVE_REPLAY" != true ]]; then
  ln -sfn "releases/$COMMIT" "$PREFIX/current.next"
  mv -Tf "$PREFIX/current.next" "$PREFIX/current"
fi

printf 'installed_release=%s\n' "$COMMIT"
printf 'source_subtree=%s\n' "$SOURCE_SUBTREE"
printf 'release_dir=%s\n' "$RELEASE"
