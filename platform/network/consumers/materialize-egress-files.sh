#!/usr/bin/env bash
# Project already tracked consumer files into a package/image root, not PID 1.
set -euo pipefail
case "${1:-}" in discord|model-provider) name=$1 ;; *) exit 2 ;; esac
root=${DESTDIR:-}
if [[ "$root" != /* || ! -d "$root" ]]; then
  echo 'DESTDIR must be an existing absolute staging directory, not the live root' >&2
  exit 2
fi
canonical=$(realpath -e -- "$root")
if [[ "$canonical" == / || "$canonical" != "$root" ]]; then
  echo 'DESTDIR must be a canonical non-root staging directory' >&2
  exit 2
fi
cd -- "$(dirname -- "$0")/.."
consumer=consumers/$name
sources=() destinations=() modes=() check=()
add() {
  sources+=("$1"); destinations+=("$root/$2"); modes+=("$3")
  check+=(--file "$1" "$root/$2" --mode "$root/$2" "$3")
}
for file in authority.json egress.json; do
  add "$consumer/config/$file" "etc/network-v2/$name/$file" 0644
done
for unit in "network-v2-$name-egress.service" "network-v2-$name.target"; do
  add "$consumer/systemd/$unit" "etc/systemd/system/$unit" 0644
done
add "$consumer/ready.sh" "usr/local/libexec/network-v2/$name-ready" 0755
# Only witnessed drift admits file effects. Missing/unreadable source is not drift.
classify() { python3 scripts/native-sourcecut.py "${check[@]}"; }
verdict=$(classify)
case "$verdict" in MATCH) exit 0 ;; DRIFT) ;; *) exit 2 ;; esac
for i in "${!sources[@]}"; do
  install -D -C -m "${modes[i]}" -- "${sources[i]}" "${destinations[i]}"
done
[[ "$(classify)" == MATCH ]]
