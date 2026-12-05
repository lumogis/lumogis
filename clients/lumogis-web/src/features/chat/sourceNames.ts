// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/**
 * One file Lumogis looked at for an answer (LUM-1015).
 *
 * `documentId` is the Library document the reader may open, or `null` when it is
 * gone or not theirs. `legacy` marks a ref saved before links existed (no
 * `document_id` key at all), which gets a plain pill with no "No longer in your
 * Library" note.
 */
export interface SourceItem {
  name: string;
  documentId: number | null;
  snippet: string | null;
  /**
   * Sorted, unique start pages (`page_start`) of every passage cited from this
   * document, including duplicates folded into this item (LUM-972). Empty when no
   * citation carries a page.
   */
  pages: number[];
  legacy?: boolean;
}

/** A saved ref or a streamed citation. `document_id` / `snippet` are absent on older rows. */
export interface SourceCitationLike {
  file_path: string;
  document_id?: number | null;
  snippet?: string | null;
  /** LUM-972: the page(s) of the cited passage; absent on older rows and for unpaged files. */
  page_start?: number | null;
  page_end?: number | null;
}

function pageNumber(v: unknown): number | null {
  return typeof v === "number" && Number.isInteger(v) && v >= 1 ? v : null;
}

/**
 * "p. 3", "pp. 3, 5", or "pp. 3, 5, 8, …" when there are more than three; `null` for none.
 * The "Looked at" pill lists where each passage **starts**; the document-chat strip
 * ({@link formatPageRange}) shows the full range. That difference is intended.
 */
export function formatPages(pages: ReadonlyArray<number>): string | null {
  if (pages.length === 0) return null;
  if (pages.length === 1) return `p. ${pages[0]}`;
  const shown = pages.slice(0, 3).join(", ");
  return pages.length > 3 ? `pp. ${shown}, …` : `pp. ${shown}`;
}

/** "p. 3" for one page, "pp. 3–4" for a range, `null` when the start page is unknown. */
export function formatPageRange(
  start: number | null | undefined,
  end: number | null | undefined,
): string | null {
  const s = pageNumber(start);
  if (s === null) return null;
  const e = pageNumber(end);
  // An end before the start (a corrupt payload) shows the start page only.
  return e === null || e <= s ? `p. ${s}` : `pp. ${s}\u2013${e}`;
}

/**
 * Files Lumogis looked at for an answer, once each (by document id, else by name),
 * in the order the server ranked them. Core stores uploads as `<file_id>_<name>`;
 * the id is not shown.
 */
export function sourceItems(citations: ReadonlyArray<SourceCitationLike>): SourceItem[] {
  const items: SourceItem[] = [];
  const byKey = new Map<string, SourceItem>();
  for (const c of citations) {
    const base = c.file_path.split("/").pop() ?? c.file_path;
    const name = base.replace(/^[0-9a-f]{32}_/, "");
    if (name === "") continue;
    const legacy = !("document_id" in c);
    const documentId = typeof c.document_id === "number" ? c.document_id : null;
    const key = documentId !== null ? `id:${documentId}` : `name:${name}`;
    const page = pageNumber(c.page_start);
    const existing = byKey.get(key);
    if (existing) {
      // A later passage of a document already listed: keep its page.
      if (page !== null && !existing.pages.includes(page)) {
        existing.pages.push(page);
        existing.pages.sort((a, b) => a - b);
      }
      continue;
    }
    const item: SourceItem = {
      name,
      documentId,
      snippet: documentId !== null && typeof c.snippet === "string" && c.snippet !== "" ? c.snippet : null,
      pages: page !== null ? [page] : [],
    };
    if (legacy) item.legacy = true;
    byKey.set(key, item);
    items.push(item);
  }
  return items;
}

export function sourceNames(citations: ReadonlyArray<SourceCitationLike>): string[] {
  return sourceItems(citations).map((s) => s.name);
}
