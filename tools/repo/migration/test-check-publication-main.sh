#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CHECK="$HERE/check-publication-main.sh"
tmp="$(mktemp -d -t ordivon-publish-cdc-XXXXXX)"
trap 'rm -rf "$tmp"' EXIT
repo="$tmp/source"
remote="$tmp/remote.git"
peer="$tmp/peer"
git init -q -b main "$repo"
git -C "$repo" config user.name "Offline Publication CDC"
git -C "$repo" config user.email "pub-cdc@example.invalid"
printf 'base\n' > "$repo/file.txt"
git -C "$repo" add file.txt
git -C "$repo" commit -qm "base"
base="$(git -C "$repo" rev-parse HEAD)"
git init -q --bare "$remote"
git -C "$repo" remote add origin "$remote"
git -C "$repo" push -q -u origin main

check() {
  local want_rc="$1" marker="$2" got
  set +e
  "$CHECK" "$repo" >"$tmp/out" 2>&1
  got="$?"
  set -e
  if [ "$got" != "$want_rc" ] || ! grep -F "$marker" "$tmp/out" >/dev/null; then
    echo "publication contract failed: wanted rc=$want_rc marker=$marker got=$got" >&2
    cat "$tmp/out" >&2
    exit 1
  fi
  if [ "$want_rc" != 65 ]; then
    grep -Fx 'publicationScope=GIT_OBSERVATION_ONLY' "$tmp/out" >/dev/null
    grep -Fx 'primaryCheckoutStanding=PASS' "$tmp/out" >/dev/null
    grep -Fx 'testStanding=NOT_EVALUATED' "$tmp/out" >/dev/null
    grep -Fx 'releaseStanding=NOT_EVALUATED' "$tmp/out" >/dev/null
  fi
  test -z "$(git -C "$repo" status --porcelain)"
}
check 0 'publication=SYNCED'

# Publication is a read-only consumer of Git objects, not an object producer.
# A staged, unique nested tree must be rejected without materializing that
# tree or changing the index. Optional cache refresh is also not permitted.
mkdir -p "$repo/unique-staged/nested"
printf 'unpublished staged content\n' > "$repo/unique-staged/nested/file"
git -C "$repo" add unique-staged
object_snapshot() {
  (cd "$repo/.git" && find objects -type f -printf '%P\n' | LC_ALL=C sort && sha256sum index)
}
object_snapshot > "$tmp/source-before"
set +e
"$CHECK" "$repo" > "$tmp/out" 2>&1
status="$?"
set -e
test "$status" -eq 65
object_snapshot > "$tmp/source-after"
if ! cmp -s "$tmp/source-before" "$tmp/source-after"; then
  echo 'read-only publication check mutated index or object store' >&2
  diff -u "$tmp/source-before" "$tmp/source-after" >&2 || true
  exit 1
fi
git -C "$repo" restore --staged -- unique-staged
rm -r "$repo/unique-staged"
check 0 'publication=SYNCED'

# Clean qualification must leave the source storage and index unchanged too.
object_snapshot > "$tmp/source-before"
"$CHECK" "$repo" > "$tmp/out" 2>&1
object_snapshot > "$tmp/source-after"
cmp "$tmp/source-before" "$tmp/source-after"
grep -Fx 'publication=SYNCED' "$tmp/out" >/dev/null

# Index-only mode and intent-to-add changes are still disqualifying after
# replacing write-tree with the native read-only comparison.
git -C "$repo" update-index --chmod=+x file.txt
object_snapshot > "$tmp/source-before"
set +e
"$CHECK" "$repo" > "$tmp/out" 2>&1
status="$?"
set -e
test "$status" -eq 65
object_snapshot > "$tmp/source-after"
cmp "$tmp/source-before" "$tmp/source-after"
git -C "$repo" restore --staged -- file.txt
printf '' > "$repo/intent.txt"
git -C "$repo" add --intent-to-add intent.txt
object_snapshot > "$tmp/source-before"
set +e
"$CHECK" "$repo" > "$tmp/out" 2>&1
status="$?"
set -e
test "$status" -eq 65
object_snapshot > "$tmp/source-after"
cmp "$tmp/source-before" "$tmp/source-after"
git -C "$repo" restore --staged -- intent.txt
rm -f "$repo/intent.txt"
check 0 'publication=SYNCED'

# Exact repository authority, not merely a clean checkout somewhere.
# The foreign repository is clean and published. The intended repository
# has unique dirty bytes. A provider observation from the foreign repository
# cannot establish publication of the intended source.
foreign="$tmp/foreign"
git clone -q -b main "$remote" "$foreign"
foreign_head="$(git -C "$foreign" rev-parse HEAD)"
printf 'unique-unpublished-bytes\n' > "$repo/file.txt"
reject_context() {
  local got
  set +e
  "$@" >"$tmp/out" 2>&1
  got="$?"
  set -e
  if [ "$got" != 65 ] || ! grep -F 'repository context' "$tmp/out" >/dev/null; then
    echo "source context contract failed: expected rc=65 got=$got" >&2
    cat "$tmp/out" >&2
    return 1
  fi
}
failures=0
reject_context env GIT_DIR="$foreign/.git" GIT_WORK_TREE="$foreign" "$CHECK" "$repo" || failures=$((failures+1))
reject_context env GIT_INDEX_FILE="$foreign/.git/index" "$CHECK" "$repo" || failures=$((failures+1))
reject_context env GIT_CONFIG_COUNT=0 "$CHECK" "$repo" || failures=$((failures+1))
reject_context env GIT_GRAFT_FILE="$tmp/foreign-grafts" "$CHECK" "$repo" || failures=$((failures+1))
reject_context env GIT_COMMON_DIR="$foreign/.git" "$CHECK" "$repo" || failures=$((failures+1))
mkdir "$foreign/subdir"
reject_context "$CHECK" "$foreign/subdir" || failures=$((failures+1))
reject_context env GIT_DIR="$foreign/.git" GIT_WORK_TREE="$foreign" "$HERE/integrate-main.sh" "$repo" "$foreign_head" || failures=$((failures+1))
test "$(cat "$repo/file.txt")" = unique-unpublished-bytes
test "$(git -C "$foreign" rev-parse HEAD)" = "$foreign_head"
test ! -e "$foreign/.git/ordivon-main-integration.lock" || failures=$((failures+1))
git -C "$repo" restore --worktree -- file.txt
rmdir "$foreign/subdir"
check 0 'publication=SYNCED'
test "$failures" -eq 0

# An existing replacement commit must not redefine the immutable HEAD
# tree being qualified. Produce a different tree without changing main.
alt_blob="$(printf 'different replacement tree\n' | git -C "$repo" hash-object -w --stdin)"
alt_tree="$(printf '100644 blob %s\tfile.txt\n' "$alt_blob" | git -C "$repo" mktree)"
alt_commit="$(printf 'replacement\n' | git -C "$repo" commit-tree "$alt_tree")"
git -C "$repo" replace "$base" "$alt_commit"
test "$(git -C "$repo" rev-parse 'HEAD^{tree}')" = "$alt_tree"
set +e
"$CHECK" "$repo" >"$tmp/out" 2>&1
got="$?"
set -e
test "$got" -eq 0
grep -Fx 'publication=SYNCED' "$tmp/out" >/dev/null
test "$(git -C "$repo" rev-parse refs/heads/main)" = "$base"
test "$(cat "$repo/file.txt")" = base
git -C "$repo" replace -d "$base" >/dev/null
check 0 'publication=SYNCED'

# Negative controls: Git hides source-byte drift behind index flags even
# when write-tree, diff --quiet and status would otherwise certify main.
git -C "$repo" update-index --assume-unchanged file.txt
printf 'undetected-source-change\n' > "$repo/file.txt"
check 65 'tracked source index hides'
git -C "$repo" update-index --no-assume-unchanged file.txt
git -C "$repo" restore --worktree -- file.txt
check 0 'publication=SYNCED'
git -C "$repo" update-index --skip-worktree file.txt
printf 'other-hidden-source-change\n' > "$repo/file.txt"
check 65 'tracked source index hides'
git -C "$repo" update-index --no-skip-worktree file.txt
git -C "$repo" restore --worktree -- file.txt
check 0 'publication=SYNCED'
printf 'local-only\n' > "$repo/local.txt"
git -C "$repo" add local.txt
git -C "$repo" commit -qm "local"
check 20 'publication=LOCAL_AHEAD_PR_REQUIRED'
git clone -q -b main "$remote" "$peer"
git -C "$peer" config user.name "Offline Publication CDC"
git -C "$peer" config user.email "pub-cdc@example.invalid"
printf 'remote-only\n' > "$peer/remote.txt"
git -C "$peer" add remote.txt
git -C "$peer" commit -qm "remote"
git -C "$peer" push -q origin main
check 23 'publication=TRACKING_REF_STALE'
git -C "$repo" fetch -q origin refs/heads/main:refs/remotes/origin/main
check 22 'publication=DIVERGED_RECONCILE_WITH_PR'
git -C "$repo" reset -q --hard "$base"
check 21 'publication=LOCAL_BEHIND_REVIEW_AND_FETCH'
git -C "$repo" update-ref -d refs/remotes/origin/main
check 23 'publication=TRACKING_REF_MISSING'
printf 'dirty\n' >> "$repo/file.txt"
set +e
"$CHECK" "$repo" >"$tmp/out" 2>&1
got="$?"
set -e
test "$got" -eq 65
grep -F 'primary checkout is not synchronized with main' "$tmp/out" >/dev/null
# SHA-256 is a supported native Git repository object format. A remote's
# valid 64-digit object name must not be mistaken for a corrupt SHA-1 identity.
sha256_repo="$tmp/sha256-source"
sha256_remote="$tmp/sha256-remote.git"
git init -q -b main --object-format=sha256 "$sha256_repo"
git -C "$sha256_repo" config user.name "Offline Publication SHA256 CDC"
git -C "$sha256_repo" config user.email "pub-sha256-cdc@example.invalid"
printf 'sha256-base\n' > "$sha256_repo/proof.txt"
git -C "$sha256_repo" add proof.txt
git -C "$sha256_repo" commit -qm "sha256-base"
git init -q --bare --object-format=sha256 "$sha256_remote"
git -C "$sha256_repo" remote add origin "$sha256_remote"
git -C "$sha256_repo" push -q -u origin main
previous_repo="$repo"
repo="$sha256_repo"
check 0 'publication=SYNCED'
sha256_peer="$tmp/sha256-peer"
git clone -q -b main "$sha256_remote" "$sha256_peer"
git -C "$sha256_peer" config user.name "Offline Publication SHA256 CDC"
git -C "$sha256_peer" config user.email "pub-sha256-cdc@example.invalid"
printf 'sha256-remote-advance\n' > "$sha256_peer/new-proof.txt"
git -C "$sha256_peer" add new-proof.txt
git -C "$sha256_peer" commit -qm "advance-sha256"
git -C "$sha256_peer" push -q origin main
check 23 'publication=TRACKING_REF_STALE'
git -C "$sha256_repo" fetch -q origin refs/heads/main:refs/remotes/origin/main
check 21 'publication=LOCAL_BEHIND_REVIEW_AND_FETCH'
repo="$previous_repo"
# A real shallow graph can hide a proven ancestor edge. The read-only
# inspector must report uncertainty, not prescribe divergent reconciliation.
shallow_repo="$tmp/shallow-source"
shallow_remote="$tmp/shallow-remote.git"
shallow_writer="$tmp/shallow-writer"
git init -q -b main "$shallow_writer"
git -C "$shallow_writer" -c user.name=probe -c user.email=probe@example.invalid commit --allow-empty -qm base
git init -q --bare "$shallow_remote"
git -C "$shallow_writer" push -q "$shallow_remote" main
git clone -q -b main --depth=1 "file://$shallow_remote" "$shallow_repo"
previous_repo="$repo"
repo="$shallow_repo"
check 0 'publication=SYNCED'
shallow_base="$(git -C "$repo" rev-parse HEAD)"
git -C "$shallow_writer" -c user.name=probe -c user.email=probe@example.invalid commit --allow-empty -qm advance
git -C "$shallow_writer" push -q "$shallow_remote" main
git -C "$repo" fetch -q --depth=1 origin main
shallow_tip="$(git -C "$repo" rev-parse origin/main)"
git -C "$shallow_writer" merge-base --is-ancestor "$shallow_base" "$shallow_tip"
object_snapshot > "$tmp/source-before"
check 25 'publication=HISTORY_RELATION_UNKNOWN'
grep -Fx 'historyReason=SHALLOW_HISTORY' "$tmp/out"
grep -Fx 'historyPredicate=BOTH_ANCESTRY_DIRECTIONS' "$tmp/out"
grep -Fx 'historyGitExit=1' "$tmp/out"
grep -Fx 'historyNextAction=COMPLETE_SHALLOW_HISTORY_AND_REINSPECT' "$tmp/out"
object_snapshot > "$tmp/source-after"
cmp "$tmp/source-before" "$tmp/source-after"
git -C "$repo" fetch -q --unshallow origin main
check 21 'publication=LOCAL_BEHIND_REVIEW_AND_FETCH'
# Inject only a failed Git observation in the disposable fixture. All
# repository qualification and other Git operations still use native Git.
real_git="$(command -v git)"
mkdir "$tmp/fault-bin"
cat > "$tmp/fault-bin/git" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *' merge-base --is-ancestor '* ]]; then
  if [[ "$FAULT_MODE" == ancestry-first ]]; then exit 128; fi
  if [[ "$FAULT_MODE" == ancestry-second && "${@: -2:1}" == "$FAULT_LOCAL" ]]; then exit 128; fi
fi
if [[ "$*" == *' rev-parse --is-shallow-repository' ]]; then
  case "$FAULT_MODE" in
    completeness) exit 128 ;;
    malformed) echo unexpected; exit 0 ;;
  esac
fi
exec "$REAL_GIT" "$@"
EOF
chmod +x "$tmp/fault-bin/git"
fault_check() {
  local mode="$1" reason="$2" predicate="$3" code="$4" got
  set +e
  PATH="$tmp/fault-bin:$PATH" REAL_GIT="$real_git" FAULT_MODE="$mode" FAULT_LOCAL="$shallow_base" "$CHECK" "$repo" >"$tmp/out" 2>&1
  got=$?
  set -e
  test "$got" -eq 25
  grep -Fx 'publication=HISTORY_RELATION_UNKNOWN' "$tmp/out"
  grep -Fx "historyReason=$reason" "$tmp/out"
  grep -Fx "historyPredicate=$predicate" "$tmp/out"
  grep -Fx "historyGitExit=$code" "$tmp/out"
  grep -Fx 'historyNextAction=CHECK_GIT_HISTORY_AND_REINSPECT' "$tmp/out"
}
fault_check ancestry-first ANCESTRY_QUERY_FAILED REMOTE_IS_ANCESTOR_OF_LOCAL 128
fault_check ancestry-second ANCESTRY_QUERY_FAILED LOCAL_IS_ANCESTOR_OF_REMOTE 128
check 21 'publication=LOCAL_BEHIND_REVIEW_AND_FETCH'
# A true divergent complete history reaches the completeness query.
git -C "$repo" -c user.name=probe -c user.email=probe@example.invalid commit --allow-empty -qm divergent
fault_check completeness HISTORY_COMPLETENESS_QUERY_FAILED HISTORY_IS_COMPLETE 128
fault_check malformed HISTORY_COMPLETENESS_RESPONSE_INVALID HISTORY_IS_COMPLETE 0
check 22 'publication=DIVERGED_RECONCILE_WITH_PR'
repo="$previous_repo"
echo 'PASS publication source/main/remote contract: sync, ahead, stale, divergent, behind, missing, dirty, typed uncertainty, recovery'
