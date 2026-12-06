#!/usr/bin/env bash
# Commit and push what a data run wrote.
#
#   publish.sh "<commit message>" "<command that rebuilds it>" <folder or file>...
#
# Everything published here is rebuilt from scratch on every run. So when another
# push reached the repository first, the run starts again from that version and
# rebuilds, instead of merging generated files. A change the build makes outside
# the listed folders is reported as a warning, and never blocks the push.
set -uo pipefail
msg=$1
rebuild=$2
shift 2
git config user.name "KA82205"
git config user.email "KA82205@users.noreply.github.com"

for attempt in 1 2 3; do
  paths=()
  for p in "$@"; do [ -e "$p" ] && paths+=("$p"); done
  [ ${#paths[@]} -gt 0 ] && git add -A -- "${paths[@]}"
  if git diff --cached --quiet; then
    echo "Nothing new to publish."
  else
    git commit -q -m "$msg $(date -u +%Y-%m-%dT%H:%MZ)"
    if ! git push -q origin HEAD:main; then
      echo "Another update reached the repository first. Rebuilding on top of it (try $attempt of 3)."
      git fetch -q origin main && git reset -q --hard origin/main
      bash -c "$rebuild" || echo "::warning title=Rebuild::The rebuild did not finish; publishing what it wrote."
      continue
    fi
    echo "Published."
  fi
  left=$(git status --porcelain | tr '\n' ' ')
  [ -z "$left" ] || echo "::warning title=Not published::The build changed files outside the published folders: $left"
  exit 0
done
echo "::error title=Not published::Could not publish after 3 tries."
exit 1
