// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { safeHttpUrl } from "../../util/safeHttpUrl";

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
  /**
   * LUM-1037: whose file this is, for the reader: Core's label on the first citation of the
   * document. `null` when it is gone, not theirs, saved before labels, or not exactly one of
   * the two values (saved refs are free-form).
   */
  whose?: "yours" | "household" | null;
  /** LUM-56: "web" for a page the answer was given from a web search; absent means a document. */
  kind?: "document" | "web";
  /** LUM-56: the page's address; web items only. Link it only after {@link isWebUrl}. */
  url?: string;
}

/** A saved ref or a streamed citation. `document_id` / `snippet` are absent on older rows. */
export interface SourceCitationLike {
  /** Absent on a saved web ref (LUM-56). */
  file_path?: string;
  /** LUM-56: a saved ref `{kind: "web", url, title}` is a web page, not a document. */
  kind?: string;
  url?: string;
  title?: string;
  document_id?: number | null;
  snippet?: string | null;
  /** LUM-972: the page(s) of the cited passage; absent on older rows and for unpaged files. */
  page_start?: number | null;
  page_end?: number | null;
  /** LUM-1037: "yours" / "household" for the reader; anything else counts as unlabelled. */
  whose?: unknown;
}

function pageNumber(v: unknown): number | null {
  return typeof v === "number" && Number.isInteger(v) && v >= 1 ? v : null;
}

/**
 * "p. 3", "pp. 3, 5", or "pp. 3, 5, 8, …" when there are more than three; `null` for none.
 * The "Looked at" pill lists where each passage **starts**; {@link formatPageRange} shows
 * the full range. That difference is intended.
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
    if (c.kind === "web") {
      const web = webItem(c.url, c.title);
      if (web !== null && !byKey.has(sourceKey(web))) {
        byKey.set(sourceKey(web), web);
        items.push(web);
      }
      continue;
    }
    if (typeof c.file_path !== "string") continue;
    // Core's display names have no upload id since LUM-1082; this strip stays because citations
    // here come from raw paths, and for older servers.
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
      whose: documentId !== null && (c.whose === "yours" || c.whose === "household") ? c.whose : null,
    };
    if (legacy) item.legacy = true;
    byKey.set(key, item);
    items.push(item);
  }
  return items;
}

/** The page's host for a name when it has no title; `null` when the address does not parse. */
function hostOf(url: string): string | null {
  try {
    return new URL(url).hostname || null;
  } catch {
    return null;
  }
}

function webItem(url: unknown, title: unknown, host?: unknown): SourceItem | null {
  if (typeof url !== "string" || url === "") return null;
  const t = typeof title === "string" ? title.trim() : "";
  const h = typeof host === "string" && host !== "" ? host : hostOf(url);
  const name = t !== "" ? t : (h ?? url);
  return { name, documentId: null, snippet: null, pages: [], kind: "web", url };
}

/** LUM-56: the pages whose text reached the model (`lumogis.web_sources`), once each by address. */
export function webSourceItems(sources: ReadonlyArray<{ url: string; title: string; host?: string }>): SourceItem[] {
  const out: SourceItem[] = [];
  const seen = new Set<string>();
  for (const w of sources) {
    const item = webItem(w.url, w.title, w.host);
    if (item === null || seen.has(item.url as string)) continue;
    seen.add(item.url as string);
    out.push(item);
  }
  return out;
}

/** Only http and https addresses become links; anything else (`javascript:`) stays plain text. */
export function isWebUrl(url: string | undefined): url is string {
  return safeHttpUrl(url) !== null;
}

/** One key per listed source: a web page by address, a document by id, else by name. */
export function sourceKey(item: SourceItem): string {
  if (item.kind === "web") return `url:${item.url ?? item.name}`;
  return item.documentId !== null ? `id:${item.documentId}` : `name:${item.name}`;
}

export interface SourceCounts {
  yours: number;
  household: number;
  other: number;
  /** LUM-56: web pages the answer was given. */
  web: number;
}

/**
 * How many listed documents are the reader's own, the household's, or unlabelled (LUM-1037).
 * Counts only listed sources; a file read whole as an attachment is not a source here: it is
 * shown on the question and in the steps, so counting it would make the line disagree with
 * the list it opens.
 */
export function sourceCounts(items: ReadonlyArray<SourceItem>): SourceCounts {
  const seen = new Set<string>();
  const counts: SourceCounts = { yours: 0, household: 0, other: 0, web: 0 };
  for (const item of items) {
    const key = sourceKey(item);
    if (seen.has(key)) continue;
    seen.add(key);
    if (item.kind === "web") counts.web += 1;
    else if (item.whose === "yours") counts.yours += 1;
    else if (item.whose === "household") counts.household += 1;
    else counts.other += 1;
  }
  return counts;
}

export function sourceNames(citations: ReadonlyArray<SourceCitationLike>): string[] {
  return sourceItems(citations).map((s) => s.name);
}
