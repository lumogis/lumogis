// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The first price in a text, as a number. No conversion between currencies.

const SPACE = String.raw`[ \u00a0\u202f]`;
/** Digits, in groups of three parted by one of `parts`; a fourth digit means it was no group. */
const amount = (parts: string): string =>
  String.raw`(?<![\d.,])(?:\d{1,3}(?:[${parts}]\d{3}(?!\d))+|\d+)(?:[.,]\d{1,2}(?!\d))?`;
// After "$" a plain space doesn't group: "$50 200 km away".
const TIGHT = amount(String.raw`.,'\u00a0\u202f`);
const SPACED = amount(String.raw`.,' \u00a0\u202f`);
const UNIT = String.raw`(?:€|£|EUR\b|Euros?\b|AUD\b|USD\b|GBP\b|CHF\b)`;
const PRICE = new RegExp(
  [
    String.raw`\$${SPACE}?(${TIGHT})(k\b)?`,
    String.raw`(?:€|£|\bEUR|\bAUD|\bUSD|\bGBP|\bCHF)${SPACE}?(${SPACED})(k\b)?`,
    // The sign after the number; in "iPhone 13 €500" it belongs to what follows.
    String.raw`(${SPACED})(k)?(?:[.,][-–—])?(?:${UNIT}(?!\d)|${SPACE}${UNIT}(?!${SPACE}?\d{2}))`,
  ].join("|"),
  "i",
);
// "Free" counts only when it stands alone, not in "free delivery".
const FREE = /(^|\n)\s*(free|for free|zu verschenken|gratis)\s*($|\n)/i;

export function parsePrice(text: string): number | null {
  const found = PRICE.exec(text);
  const raw = found?.[1] ?? found?.[3] ?? found?.[5];
  if (raw === undefined) return FREE.test(text) ? 0 : null;
  const thousands = found?.[2] ?? found?.[4] ?? found?.[6];
  const decimals = /[.,](\d{1,2})$/.exec(raw);
  const whole = (decimals ? raw.slice(0, decimals.index) : raw).replace(/\D/g, "");
  const value = Number(decimals ? `${whole}.${decimals[1]}` : whole) * (thousands ? 1000 : 1);
  return Number.isFinite(value) ? value : null;
}
