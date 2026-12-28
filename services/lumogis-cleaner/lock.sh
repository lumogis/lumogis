#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Pins the packages with hashes: requirements.in -> requirements.txt (needs uv).
# torch stays out, because the Dockerfile installs it from PyTorch's CPU index. A first run finds
# the GPU packages that torch asks for on x86-64, the second one leaves them out.
set -euo pipefail
cd "$(dirname "$0")"

compile() {
  uv pip compile requirements.in --universal --python-version 3.12 --generate-hashes \
    --no-header --quiet --no-emit-package torch "$@"
}

leave_out=()
while read -r name; do
  leave_out+=(--no-emit-package "$name")
done < <(compile | grep -oE '^(nvidia[a-z0-9-]*|cuda[a-z0-9-]*|triton)' | sort -u)

locked="$(compile "${leave_out[@]}" | sed '/^# The following packages were excluded/,$d')"
{
  echo "# Made by lock.sh from requirements.in. torch and its GPU packages are left out."
  printf '%s\n' "$locked"
} > requirements.txt
