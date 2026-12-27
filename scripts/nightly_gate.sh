#!/usr/bin/env bash
# Decide whether a scheduled nightly attempt should do the work, and for which trading day.
#
# GitHub delivers this repository's schedules hours late (5-7 h measured), so the workflow
# asks for an attempt every 30 minutes through the day and this gate lets exactly one
# through: the first that starts after the 18:30 Warsaw cut-off, or any attempt that finds
# the previous trading day's digest still missing. Every other attempt ends in seconds.
#
# The trading day follows pipeline.nightly_date: before the 17:05 close it is the last
# weekday whose session has finished.
#
# A scheduled attempt never picks an exchange holiday: it falls back to the last session
# (src/undercurrent/gpw_calendar.py), whose digest is normally out already. A run started by
# hand for a holiday goes through, and the pipeline records the day as closed.
#
# Prints "date=YYYY-MM-DD", "go=true|false" and "reason=..." (GITHUB_OUTPUT format).
# Usage: nightly_gate.sh <schedule|workflow_dispatch> <requested date|today>
# Env:   NOW      "YYYY-MM-DD HH:MM" Warsaw time, for tests (default: the clock)
#        DIGEST_EXISTS  command that succeeds if the digest of $1 is on main
#                       (default: asks the GitHub API; needs GH_TOKEN and GITHUB_REPOSITORY)
#        PYTHON   interpreter for the calendar (default: python3)
set -euo pipefail
event="${1:-schedule}"
requested="${2:-today}"
calendar="$(dirname "$0")/../src/undercurrent/gpw_calendar.py"
python="${PYTHON:-python3}"

if [ -n "${NOW:-}" ]; then
  today="${NOW%% *}"
  hm="${NOW##* }"
  hm="${hm/:/}"
else
  today=$(TZ=Europe/Warsaw date +%F)
  hm=$(TZ=Europe/Warsaw date +%H%M)
fi

digest_exists() {
  if [ -n "${DIGEST_EXISTS:-}" ]; then
    $DIGEST_EXISTS "$1"
  else
    local path="repos/${GITHUB_REPOSITORY}/contents/digests/${1:0:4}/${1:5:2}/${1:8:2}.md"
    local out rc=0 status
    out=$(gh api -i "$path" 2>&1) || rc=$?
    status=$(printf '%s\n' "$out" | awk 'toupper($1) ~ /^HTTP\// { code=$2 } END { print code }')
    if [ "$rc" -eq 0 ] || [ "$status" = "200" ]; then
      return 0
    fi
    if [ "$status" = "404" ]; then
      return 1
    fi
    echo "nightly_gate: GitHub API check for $path failed (rc=$rc, status=${status:-none})" >&2
    printf '%s\n' "$out" | head -n 5 >&2
    exit 1
  fi
}

day="$today"
if [ "$((10#$hm))" -lt 1705 ]; then day=$(date -u -d "$day -1 day" +%F); fi
while [ "$(date -u -d "$day" +%u)" -ge 6 ]; do day=$(date -u -d "$day -1 day" +%F); done

if [ "$event" != "schedule" ]; then
  if [ "$requested" != "today" ]; then day="$requested"; fi
  echo "date=$day"
  echo "go=true"
  echo "reason=started by hand"
  exit 0
fi

session=$("$python" "$calendar" last-session "$day")
if [ "$session" != "$day" ]; then
  why=$("$python" "$calendar" closed "$day" || true)
  day="$session"
  echo "date=$day"
  if digest_exists "$day"; then
    echo "go=false"
    echo "reason=GPW closed ($why); the digest for $day is already out"
  else
    echo "go=true"
    echo "reason=GPW closed ($why); no digest for $day yet"
  fi
  exit 0
fi

echo "date=$day"
if [ "$day" = "$today" ] && [ "$((10#$hm))" -lt 1835 ]; then
  echo "go=false"
  echo "reason=before the 18:30 cut-off"
elif digest_exists "$day"; then
  echo "go=false"
  echo "reason=the digest for $day is already out"
else
  echo "go=true"
  echo "reason=no digest for $day yet"
fi
