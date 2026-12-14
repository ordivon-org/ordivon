#!/usr/bin/env bash
# Read-only source-publication fence: no fetch, push, ref update or checkout.
set -euo pipefail
[ "$#" -eq 1 ] || { echo "usage: $0 PRIMARY_REPOSITORY" >&2; exit 64; }
repo="$1"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/primary-git-context.sh"
qualify_primary_git_context "$repo"
export GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1
"$script_dir/check-primary-main.sh" "$repo" >/dev/null
# Explicit observation boundary: a clean Git checkout is not test or release evidence.
printf 'publicationScope=GIT_OBSERVATION_ONLY\nprimaryCheckoutStanding=PASS\ntestStanding=NOT_EVALUATED\nreleaseStanding=NOT_EVALUATED\n'
local_head="$(git -C "$repo" rev-parse refs/heads/main)"
tracking="$(git -C "$repo" rev-parse --verify refs/remotes/origin/main 2>/dev/null)" || {
  echo "publication=TRACKING_REF_MISSING" >&2; exit 23;
}
live="$(git -C "$repo" ls-remote --exit-code origin refs/heads/main 2>/dev/null)" || {
  echo "publication=REMOTE_UNREACHABLE_OR_BRANCH_MISSING" >&2; exit 24;
}
remote_head="${live%%[[:space:]]*}"
# The source repository's native Git object format, not a historical
# SHA-1-only assumption, determines the valid remote commit OID length.
object_format="$(git -C "$repo" rev-parse --show-object-format=storage 2>/dev/null)" || {
  echo "publication=REMOTE_IDENTITY_INVALID" >&2; exit 24;
}
case "$object_format" in
  sha1) oid_hex_length=40 ;;
  sha256) oid_hex_length=64 ;;
  *) echo "publication=REMOTE_IDENTITY_INVALID" >&2; exit 24 ;;
esac
oid_pattern="^[[:xdigit:]]{$oid_hex_length}$"
[[ "$remote_head" =~ $oid_pattern ]] || {
  echo "publication=REMOTE_IDENTITY_INVALID" >&2; exit 24;
}
printf 'localMain=%s\nremoteMain=%s\ntrackedMain=%s\n' "$local_head" "$remote_head" "$tracking"
if [ "$tracking" != "$remote_head" ]; then
  echo "publication=TRACKING_REF_STALE"
  exit 23
fi
if [ "$local_head" = "$remote_head" ]; then
  echo "publication=SYNCED"
  exit 0
fi
unknown_history() {
  printf 'publication=HISTORY_RELATION_UNKNOWN\nhistoryReason=%s\nhistoryPredicate=%s\nhistoryGitExit=%s\nhistoryNextAction=%s\n' "$1" "$2" "$3" "$4"
  exit 25
}
if git -C "$repo" merge-base --is-ancestor "$remote_head" "$local_head"; then
  echo "publication=LOCAL_AHEAD_PR_REQUIRED"
  exit 20
else
  rc=$?
  [ "$rc" -eq 1 ] || unknown_history ANCESTRY_QUERY_FAILED REMOTE_IS_ANCESTOR_OF_LOCAL "$rc" CHECK_GIT_HISTORY_AND_REINSPECT
fi
if git -C "$repo" merge-base --is-ancestor "$local_head" "$remote_head"; then
  echo "publication=LOCAL_BEHIND_REVIEW_AND_FETCH"
  exit 21
else
  rc=$?
  [ "$rc" -eq 1 ] || unknown_history ANCESTRY_QUERY_FAILED LOCAL_IS_ANCESTOR_OF_REMOTE "$rc" CHECK_GIT_HISTORY_AND_REINSPECT
fi
# Negative ancestry in a shallow graph does not establish divergence.
shallow="$(git -C "$repo" rev-parse --is-shallow-repository)" ||
  unknown_history HISTORY_COMPLETENESS_QUERY_FAILED HISTORY_IS_COMPLETE "$?" CHECK_GIT_HISTORY_AND_REINSPECT
case "$shallow" in
  true) unknown_history SHALLOW_HISTORY BOTH_ANCESTRY_DIRECTIONS 1 COMPLETE_SHALLOW_HISTORY_AND_REINSPECT ;;
  false) ;;
  *) unknown_history HISTORY_COMPLETENESS_RESPONSE_INVALID HISTORY_IS_COMPLETE 0 CHECK_GIT_HISTORY_AND_REINSPECT ;;
esac
echo "publication=DIVERGED_RECONCILE_WITH_PR"
exit 22
