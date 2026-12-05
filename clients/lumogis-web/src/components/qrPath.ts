// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — geometry for the locally drawn QR code. Pure, and in its own .ts file because a
// component file may export only components (react-refresh/only-export-components).

/**
 * One run per row of consecutive dark modules, `M{x} {y}h{len}v1h-{len}z`, merged into a single
 * path string. `dimension` is the matrix size; the matrix already carries its quiet zone.
 */
export function qrPath(matrix: ReadonlyArray<ReadonlyArray<boolean>>): { d: string; dimension: number } {
  const parts: string[] = [];
  matrix.forEach((row, y) => {
    let x = 0;
    while (x < row.length) {
      if (!row[x]) {
        x += 1;
        continue;
      }
      let end = x;
      while (end < row.length && row[end]) end += 1;
      const len = end - x;
      parts.push(`M${x} ${y}h${len}v1h-${len}z`);
      x = end;
    }
  });
  return { d: parts.join(""), dimension: matrix.length };
}

/** A whole number of CSS pixels per module (at least 4), so no module is drawn unequal. */
export function qrPixelSize(dimension: number, minSize: number): number {
  return dimension * Math.max(4, Math.ceil(minSize / dimension));
}
