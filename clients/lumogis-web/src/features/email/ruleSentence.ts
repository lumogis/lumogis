// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import type { RuleMatch } from "../../api/meEmailLabels";

/** A classification rule in words. A list means any of its entries; different
 *  conditions must all hold. */
export function ruleSentence(match: RuleMatch, label: string, then = " → "): string {
  const parts: string[] = [];
  const add = (words: string, values: string[] | null | undefined) => {
    if (values?.length) parts.push(`${words} ${values.join(", ")}`);
  };
  add("from", match.sender);
  add("from everyone at", match.sender_domain);
  add("subject contains", match.subject_contains);
  add("message text contains", match.body_contains);
  if (match.bulk_header) parts.push("it is bulk mail");
  return `${parts.join(" and ")}${then}${label}`;
}
