#!/usr/bin/env bash
# Start the next Premier League live run while a match is on or coming up.
#
#   next-run-epl.sh          wait as long as `python -m epl watch` says, then start it
#   next-run-epl.sh --now    start it straight away
#
# The same idea as next-run.sh for MLS: GitHub starts scheduled runs late, or skips
# them, when it is busy, so while a match is on or due within 12 hours each live run
# starts the next one itself (every 10 minutes from 90 minutes before kickoff until
# the result is in, up to 30 minutes apart before that).
set -uo pipefail
wait=$(python -m epl watch)
if [ -z "$wait" ]; then
  echo "No match on or coming up."
  exit 0
fi
if [ "${1:-}" != "--now" ]; then
  echo "Next run in $wait minutes."
  sleep $((wait * 60))
fi
for try in 1 2 3; do
  if gh workflow run epl-live.yml --ref main; then
    echo "Started the next run."
    exit 0
  fi
  sleep 20
done
echo "::warning title=Next run::Could not start the next run; the schedule will pick it up."
exit 0
