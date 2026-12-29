// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/** "Alex", "Alex and Sam", "Alex, Sam and Kim". */
export function namesList(names: readonly string[]): string {
  if (names.length < 2) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
