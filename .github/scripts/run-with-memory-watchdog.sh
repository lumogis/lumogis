#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-1025 — run a command under a host-memory watchdog, and stop it before the kernel has to.
#
# The web-e2e lane shares an 8 GB host with a household stack whose Ollama can load a 5 GB model
# at any moment. On 2026-12-01 (run 46629810259) that happened 25 minutes into the suite: the
# start-of-job preflight had seen 5.9 GB free, so no start check could have caught it, and the
# kernel's OOM killer took the lane and then the household's Ollama. This wrapper watches while
# the command runs. When host memory runs low it stops the lane itself (the --on-trip command
# kills the lane's stack, then the command's whole process group gets TERM, then KILL), so the
# memory comes back before anything else is killed. The job fails with a reason that says so.
#
# Usage: run-with-memory-watchdog.sh [options] -- command [args...]
#   --min-avail-mb N   trip when MemAvailable is below N MB (default 500, ADR 284)
#   --max-psi-full X   trip when /proc/pressure/memory `full avg10` is at or above X (default 10)
#   --samples K        ... for K samples in a row (default 2)
#   --interval S       seconds between samples (default 2)
#   --on-trip CMD      run CMD (with bash -c) when the watchdog trips, before the command is killed
#
# Exit status: the command's own status, or 3 when the watchdog stopped it. Every run appends the
# lowest available memory and the highest pressure seen to $GITHUB_STEP_SUMMARY when it is set.
# Test hooks: WATCHDOG_MEMINFO and WATCHDOG_PSI replace /proc/meminfo and /proc/pressure/memory.
set -euo pipefail

min_avail_mb=500
max_psi_full=10
samples=2
interval=2
on_trip=""

while (($#)); do
  case "$1" in
    --min-avail-mb) min_avail_mb="$2"; shift 2 ;;
    --max-psi-full) max_psi_full="$2"; shift 2 ;;
    --samples) samples="$2"; shift 2 ;;
    --interval) interval="$2"; shift 2 ;;
    --on-trip) on_trip="$2"; shift 2 ;;
    --) shift; break ;;
    *) echo "run-with-memory-watchdog: unknown option: $1" >&2; exit 2 ;;
  esac
done
(($#)) || { echo "run-with-memory-watchdog: no command given (use -- command ...)" >&2; exit 2; }

meminfo="${WATCHDOG_MEMINFO:-/proc/meminfo}"
psi="${WATCHDOG_PSI:-/proc/pressure/memory}"

avail_mb() { awk '/^MemAvailable:/ {print int($2 / 1024); found=1} END {if (!found) print -1}' "$meminfo" 2>/dev/null || echo -1; }
# `full avg10=1.23 ...` -> 1.23. A kernel without PSI (or the file missing) reads as 0.
psi_full() { awk '/^full/ {for (i = 1; i <= NF; i++) if ($i ~ /^avg10=/) {sub(/^avg10=/, "", $i); print $i; found=1}} END {if (!found) print 0}' "$psi" 2>/dev/null || echo 0; }
# Float compare without bc: true when $1 >= $2.
ge() { awk -v a="$1" -v b="$2" 'BEGIN {exit !(a + 0 >= b + 0)}'; }

# Own session and process group, so the whole tree (make, npm, Playwright, Chromium) can be
# signalled at once. From a non-interactive shell the background child is not a group leader, so
# setsid does not fork and $! is the new group's id.
setsid "$@" &
child=$!

# A cancelled job signals this script; pass it on to the whole group.
trap 'kill -TERM -- "-$child" 2>/dev/null || true' INT TERM

lowest=-1
highest=0
low_run=0
tripped=""
while kill -0 "$child" 2>/dev/null; do
  a="$(avail_mb)"
  p="$(psi_full)"
  if ((a >= 0)) && { ((lowest < 0)) || ((a < lowest)); }; then lowest=$a; fi
  if ge "$p" "$highest"; then highest=$p; fi
  if { ((a >= 0)) && ((a < min_avail_mb)); } || ge "$p" "$max_psi_full"; then
    low_run=$((low_run + 1))
  else
    low_run=0
  fi
  if ((low_run >= samples)); then
    tripped="host memory ran low: ${a} MB available (limit ${min_avail_mb} MB), memory pressure full avg10=${p} (limit ${max_psi_full})"
    break
  fi
  sleep "$interval"
done

status=0
if [[ -n "$tripped" ]]; then
  echo "::error::memory watchdog stopped the lane: ${tripped}. Another stack on this host needed the memory (on the lumogis-laptop runner, usually the household stack loading an Ollama model). The lane was stopped first so the kernel did not have to kill anything; re-run when the host is quiet."
  kill -TERM -- "-$child" 2>/dev/null || true
  if [[ -n "$on_trip" ]]; then bash -c "$on_trip" || true; fi
  for _ in $(seq 1 10); do kill -0 "$child" 2>/dev/null || break; sleep 1; done
  kill -KILL -- "-$child" 2>/dev/null || true
  wait "$child" 2>/dev/null || true
  status=3
else
  wait "$child" || status=$?
fi

summary="Memory watchdog: lowest available ${lowest} MB, highest pressure full avg10 ${highest} (trips below ${min_avail_mb} MB or at ${max_psi_full}, ${samples} samples in a row)."
if [[ -n "$tripped" ]]; then summary="**Memory watchdog stopped the lane.** ${tripped}. ${summary}"; fi
echo "$summary"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then printf '%s\n\n' "$summary" >>"$GITHUB_STEP_SUMMARY"; fi
exit "$status"
