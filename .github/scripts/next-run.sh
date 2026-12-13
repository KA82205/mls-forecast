#!/usr/bin/env bash
# Start the next live run while a match is on or coming up.
#
#   next-run.sh          wait as long as `python run.py watch` says, then start it
#   next-run.sh --now    start it straight away
#
# GitHub starts scheduled runs late, or skips them, when it is busy. So while a match
# is on or due within 12 hours, each live run starts the next one itself: every 10
# minutes from 90 minutes before kickoff until the result is in, up to 30 minutes
# apart before that. With nothing on, the schedule takes over again.
set -uo pipefail
wait=$(python run.py watch)
if [ -z "$wait" ]; then
  echo "No match on or coming up."
  exit 0
fi
if [ "${1:-}" != "--now" ]; then
  echo "Next run in $wait minutes."
  sleep $((wait * 60))
fi
for try in 1 2 3; do
  if gh workflow run live.yml --ref main; then
    echo "Started the next run."
    exit 0
  fi
  sleep 20
done
echo "::warning title=Next run::Could not start the next run; the schedule will pick it up."
exit 0
