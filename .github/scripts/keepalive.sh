#!/usr/bin/env bash
# Weekly keepalive commit. Ends with a failure (and an ::error:: line) when the
# push is refused or the remote branch does not end up at the new commit, so
# a silent stop of the keepalive shows as a failed run.
set -euo pipefail

file="${KEEPALIVE_FILE:-.github/keepalive.txt}"
branch="$(git rev-parse --abbrev-ref HEAD)"

printf '%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" > "$file"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

git add "$file"
git commit -m "chore: keep scheduled workflows active"

if ! git push origin "HEAD:refs/heads/${branch}"; then
  echo "::error::keepalive 커밋을 ${branch}에 올리지 못함(push 거부)"
  exit 1
fi

expected="$(git rev-parse HEAD)"
actual="$(git ls-remote origin "refs/heads/${branch}" | cut -f1)"
if [ "$actual" != "$expected" ]; then
  echo "::error::keepalive push 뒤 원격 ${branch}가 새 커밋이 아님"
  exit 1
fi
echo "keepalive pushed ${expected} to ${branch}"
