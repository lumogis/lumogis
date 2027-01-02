// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1081 — the words on one Library row. Plain functions, no JSX and no hooks,
// so the page stays a layout and the wording is testable on its own.

import { isShared, type DocumentSummary } from "../../api/documents";
import { formatDateTime } from "../../util/formatTimestamp";
import { shareStatusLabel } from "./useDocuments";

export type ReadingStatus = { text: string; tone: "muted" | "danger" } | null;
export type RowFacts = { who: string; status: ReadingStatus; date: string | null };

/** A document is "shared with the household" from the list's perspective when
 *  its share lifecycle is shared/partial (owner rows keep scope='personal' but
 *  carry share_status), or it is a member-visible shared projection row. */
export function docIsShared(doc: DocumentSummary): boolean {
  return isShared(doc.share_status) || doc.scope === "shared";
}

/** Who sees the document, in the glossary's words ("Only you", "Family", "In the
 *  family folder", "Built in"); a share still in flight keeps its own words. */
export function whoSeesIt(doc: DocumentSummary): string {
  if (doc.scope === "system") return "Built in";
  const s = doc.share_status;
  if (s === "sharing" || s === "unsharing" || s === "partial") return shareStatusLabel(s);
  if (doc.in_family_folder) return "In the family folder";
  return docIsShared(doc) ? "Family" : "Only you";
}

// Core's reasons for a document without any text. Other error texts are technical.
const PLAIN_REASONS = new Set([
  "Lumogis found no text in this file.",
  "Held back: it contains text that looks like instructions for an AI.",
]);

/** Nothing for a finished document. An unknown state (a newer Core) reads as
 *  "Reading…", so it never looks ready. */
export function readingStatus(doc: DocumentSummary): ReadingStatus {
  if (doc.status === "indexed") return null;
  if (doc.status === "failed") {
    const reason = doc.error_message && PLAIN_REASONS.has(doc.error_message) ? doc.error_message : null;
    return { text: reason ?? "Couldn't read this file", tone: "danger" };
  }
  return { text: "Reading…", tone: "muted" };
}

export function rowFacts(doc: DocumentSummary): RowFacts {
  return {
    who: whoSeesIt(doc),
    status: readingStatus(doc),
    // `indexed_at` is when Lumogis last read the file, so the label uses the
    // row's own verb; "Added" would be untrue after a Rescan.
    date: doc.indexed_at ? `Read on ${formatDateTime(doc.indexed_at, { withTime: false })}` : null,
  };
}
