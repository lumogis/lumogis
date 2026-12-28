// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Looked at:" pills under an answer (LUM-1015); grouped "Yours" / "Household" / "Web" inside the
// answer line (LUM-1037, LUM-56). A file the reader can open links
// to its Library page; with a snippet, a click shows it first. A file that is gone
// stays a plain pill with a short note. Snippets are document text: rendered as a
// React text node only.

import { Link } from "react-router-dom";

import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { formatPages, isWebUrl, sourceKey, type SourceItem } from "./sourceNames";

export type { SourceItem } from "./sourceNames";

const PILL = "rounded-full border border-border px-2 py-0.5 text-foreground";

function dedupe(items: SourceItem[]): SourceItem[] {
  const byKey = new Map<string, SourceItem>();
  const out: SourceItem[] = [];
  for (const item of items) {
    const key = sourceKey(item);
    const existing = byKey.get(key);
    if (existing) {
      // Fold the pages of a repeated document into the first pill (LUM-972).
      const merged = [...new Set([...(existing.pages ?? []), ...(item.pages ?? [])])].sort((a, b) => a - b);
      existing.pages = merged;
      continue;
    }
    const copy: SourceItem = { ...item, pages: [...(item.pages ?? [])] };
    byKey.set(key, copy);
    out.push(copy);
  }
  return out;
}

/** The pill label: the file name, then a muted page note when pages are known (text node only). */
function PillLabel({ item }: { item: SourceItem }) {
  const pages = formatPages(item.pages ?? []);
  return (
    <>
      {item.name}
      {pages !== null ? (
        <span className="ml-1 text-muted-foreground" data-testid="chat-source-pages">
          {` · ${pages}`}
        </span>
      ) : null}
    </>
  );
}

/**
 * LUM-56: a web page. The address is untrusted (it came from a search result), so it is a link
 * only for http and https, in a new tab with no opener and no referrer; anything else is text.
 */
function WebPill({ item }: { item: SourceItem }) {
  if (!isWebUrl(item.url)) {
    return (
      <span className={PILL} data-testid="chat-source-pill">
        {item.name}
      </span>
    );
  }
  return (
    <a
      href={item.url}
      target="_blank"
      rel="noopener noreferrer nofollow"
      className={`${PILL} hover:bg-muted`}
      data-testid="chat-source-pill"
    >
      {item.name}
    </a>
  );
}

function Pill({ item }: { item: SourceItem }) {
  if (item.kind === "web") return <WebPill item={item} />;
  if (item.documentId === null) {
    return (
      <span className={PILL} data-testid="chat-source-pill">
        <PillLabel item={item} />
        {item.legacy === true ? null : (
          <span className="ml-1.5 text-xs text-muted-foreground">No longer in your Library</span>
        )}
      </span>
    );
  }
  const href = `/documents/${item.documentId}`;
  if (item.snippet === null) {
    return (
      <Link to={href} className={`${PILL} hover:bg-muted`} data-testid="chat-source-pill">
        <PillLabel item={item} />
      </Link>
    );
  }
  return (
    <Popover>
      <PopoverTrigger className={`${PILL} cursor-pointer hover:bg-muted`} data-testid="chat-source-pill">
        <PillLabel item={item} />
      </PopoverTrigger>
      <PopoverContent align="start">
        <p className="m-0 whitespace-pre-wrap break-words text-xs text-muted-foreground" data-testid="chat-source-snippet">
          {item.snippet}
        </p>
        <Link to={href} className="text-xs font-medium text-accent-text underline-offset-4 hover:underline">
          Open document
        </Link>
      </PopoverContent>
    </Popover>
  );
}

function Group({ label, items, testId }: { label: string; items: SourceItem[]; testId: string }) {
  if (items.length === 0) return null;
  return (
    <p className="m-0 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" data-testid={testId}>
      <span>{label}</span>
      {items.map((item) => (
        <Pill key={sourceKey(item)} item={item} />
      ))}
    </p>
  );
}

/**
 * `grouped` (LUM-1037) lists the files under "Yours", "Household", then the rest under "Looked
 * at:" (a file that is gone, not the reader's, or saved before labels). Each row shows only
 * when it has files. Ungrouped is the single "Looked at:" row.
 */
export function SourcePills({ items, grouped = false }: { items: SourceItem[]; grouped?: boolean }) {
  const unique = dedupe(items);
  if (unique.length === 0) return null;
  if (grouped) {
    const docs = unique.filter((i) => i.kind !== "web");
    const web = unique.filter((i) => i.kind === "web");
    return (
      <div className="flex flex-col gap-1 pt-1">
        <Group label="Yours" items={docs.filter((i) => i.whose === "yours")} testId="chat-sources-yours" />
        <Group
          label="Household"
          items={docs.filter((i) => i.whose === "household")}
          testId="chat-sources-household"
        />
        <Group label="Web" items={web} testId="chat-sources-web" />
        <Group label="Looked at:" items={docs.filter((i) => i.whose !== "yours" && i.whose !== "household")} testId="chat-sources" />
      </div>
    );
  }
  return (
    <p className="m-0 flex flex-wrap items-center gap-1.5 pt-1 text-xs text-muted-foreground" data-testid="chat-sources">
      <span>Looked at:</span>
      {unique.map((item) => (
        <Pill key={sourceKey(item)} item={item} />
      ))}
    </p>
  );
}
