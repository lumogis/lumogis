// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1146 — what the category and label buttons of the Email page select.
import type { EmailSignalRow } from "../../api/emailSources";
import type { CategoryItem } from "../../api/meEmailLabels";

export interface CategoryPick {
  category: string | null;
  label: string | null;
}

export const NO_PICK: CategoryPick = { category: null, label: null };

export function inPick(signal: EmailSignalRow, pick: CategoryPick): boolean {
  if (pick.category && signal.top_category !== pick.category) return false;
  return !pick.label || (signal.labels ?? []).some((l) => l.slug === pick.label);
}

/** The labels of the mail in one category, in the viewer's order. */
export function labelsIn(
  signals: EmailSignalRow[],
  taxonomy: CategoryItem[],
  category: string,
): { slug: string; label: string }[] {
  const found = new Map<string, string>();
  for (const s of signals) {
    if (s.top_category !== category) continue;
    for (const l of s.labels ?? []) {
      // A label of another category is not listed here. One the viewer doesn't
      // have (shared mail) is.
      const parent = taxonomy.find((c) => c.slug === l.slug)?.parent;
      if (parent === undefined || parent === category) found.set(l.slug, l.label);
    }
  }
  const order = (slug: string) => {
    const i = taxonomy.findIndex((c) => c.slug === slug);
    return i === -1 ? taxonomy.length : i;
  };
  return [...found.entries()]
    .map(([slug, label]) => ({ slug, label }))
    .sort((a, b) => order(a.slug) - order(b.slug));
}
