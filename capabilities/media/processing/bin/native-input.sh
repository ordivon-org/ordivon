#!/usr/bin/env bash
# Shared local carrier observation for the shell-native media adapters.
# A copy is private to this attempt, not a persistent Blob or archive.

# All three shell probes consume the captured profile, including for its digest.
# The caller supplies the media root, input label and any extra native tool after its arguments.
prepare_probe_input() {
  local root=$1 label=$2 tool
  shift 2
  artifact=$(realpath "$1")
  profile_source=$(realpath "$2")
  out=$3
  mkdir -p -- "$(dirname -- "$out")"
  if ! mkdir -- "$out"; then
    echo "evidence directory must be new: $out" >&2
    return 3
  fi
  out=$(realpath -- "$out")
  [[ -f "$artifact" ]] || { echo "$label not found: $artifact" >&2; return 66; }
  [[ -f "$profile_source" ]] || { echo "profile not found: $profile_source" >&2; return 66; }
  shift 3
  for tool in ffprobe "$@" jq sha256sum python3; do
    command -v "$tool" >/dev/null || return $?
  done
  profile="$out/profile.json"
  python3 -I "$root/src/ordivon_studio/strict_json.py" "$profile_source" "$profile"
}

input_custody_identity() {
  stat -Lc '%d:%i:%s:%y:%z' -- "$1"
}

input_custody_retire() {
  if [[ -n ${input_stage:-} ]]; then
    rm -rf -- "$input_stage"
    input_stage=
  fi
}

input_custody_start() {
  local source=$1 out=$2 before after
  [[ -f "$source" ]] || { echo "input is not a regular file" >&2; return 66; }
  before=$(input_custody_identity "$source")
  input_stage=$(mktemp -d -- "$out/.input.XXXXXX")
  trap input_custody_retire EXIT
  input_snapshot="$input_stage/$(basename -- "$source")"
  # Native COW where available; ordinary copy otherwise. Never hardlink.
  cp --reflink=auto -- "$source" "$input_snapshot"
  after=$(input_custody_identity "$source")
  if [[ "$before" != "$after" ]]; then
    echo "input changed during snapshot creation" >&2
    return 75
  fi
  chmod a-w -- "$input_snapshot"
  input_identity=$(input_custody_identity "$input_snapshot")
  # Exported as shell variables to the sourcing adapters.
  # shellcheck disable=SC2034
  input_digest="sha256:$(sha256sum < "$input_snapshot" | awk '{print $1}')"
  # shellcheck disable=SC2034
  input_size=$(stat -Lc '%s' -- "$input_snapshot")
  if [[ "$input_identity" != "$(input_custody_identity "$input_snapshot")" ]]; then
    echo "input snapshot changed during hashing" >&2
    return 75
  fi
}

input_custody_finish() {
  if [[ "$input_identity" != "$(input_custody_identity "$input_snapshot")" ]]; then
    echo "input snapshot changed during native observation" >&2
    return 75
  fi
  # Retire the temporary copy before a qualified receipt is published.
  input_custody_retire
  trap - EXIT
}
