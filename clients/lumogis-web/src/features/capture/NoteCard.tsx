// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One note on the grid (LUM-977 step 2b): its own words, line-clamped, with the media count, the
// first link's host, tag chips and the marks. One button per card; its accessible name carries
// the title (or first line) and the marks.

import { Paperclip, Pin } from "lucide-react";

import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { parseChecklist, type ChecklistItem } from "./noteChecklist";
import { findLinks, linkHost } from "./noteLinks";
import { MARK_LABEL, noteMarks, type NoteSummary } from "./noteSummary";

/** A card shows this many open items; the rest are inside the note. */
const CARD_ITEMS = 8;

function ChecklistPreview({ items }: { items: ChecklistItem[] }): JSX.Element {
  const open = items.filter((i) => !i.checked && i.text !== "");
  const ticked = items.filter((i) => i.checked && i.text !== "").length;
  return (
    <div className="text-sm" data-testid="note-card-checklist">
      {open.slice(0, CARD_ITEMS).map((item, n) => (
        <p key={n} className="m-0 truncate">
          <span aria-hidden="true">☐ </span>
          {item.text}
        </p>
      ))}
      {open.length > CARD_ITEMS ? <p className="m-0 text-muted-foreground">…</p> : null}
      {ticked > 0 ? (
        <p className="m-0 mt-1 text-xs text-muted-foreground">
          + {ticked} ticked {ticked === 1 ? "item" : "items"}
        </p>
      ) : null}
    </div>
  );
}

function firstLine(text: string): string {
  const line = text.split("\n").find((l) => l.trim().length > 0);
  return (line ?? "").trim().slice(0, 80);
}

export function NoteCard({ note, onOpen }: { note: NoteSummary; onOpen: (note: NoteSummary) => void }): JSX.Element {
  const marks = noteMarks(note);
  const empty = note.title.trim() === "" && note.text.trim() === "" && !note.url;
  const items = parseChecklist(note.text);
  const words = items ? ((items.find((i) => !i.checked) ?? items[0])?.text.slice(0, 80) ?? "") : firstLine(note.text);
  const label = note.title.trim() || words || (note.url ? linkHost(note.url) : "Empty note");
  const accessibleName = [label, ...(note.pinned ? ["pinned"] : []), ...marks.map((m) => MARK_LABEL[m].toLowerCase())].join(
    ", ",
  );
  const link = note.url ?? findLinks(note.text)[0] ?? null;

  return (
    <Button
      type="button"
      variant="ghost"
      data-testid="note-card"
      aria-label={accessibleName}
      onClick={() => onOpen(note)}
      className="mb-3 block h-auto w-full break-inside-avoid whitespace-normal rounded-lg border bg-card p-3 text-left font-normal text-card-foreground shadow-xs hover:bg-accent/40"
    >
      {empty ? (
        <p className="m-0 text-sm text-muted-foreground">Empty note</p>
      ) : (
        <>
          {note.title.trim() ? <p className="m-0 mb-1 break-words font-semibold">{note.title}</p> : null}
          {items ? (
            <ChecklistPreview items={items} />
          ) : note.text.trim() ? (
            <p className="m-0 line-clamp-[10] whitespace-pre-wrap break-words text-sm">{note.text}</p>
          ) : null}
        </>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
        {note.pinned ? <Pin aria-hidden="true" className="size-3" data-testid="note-mark-pinned" /> : null}
        {note.attachmentCount > 0 ? (
          <span className="inline-flex items-center gap-1">
            <Paperclip aria-hidden="true" className="size-3" />
            {note.attachmentCount}
          </span>
        ) : null}
        {link ? <span className="truncate">{linkHost(link)}</span> : null}
        {note.tags.map((t) => (
          <Badge key={t} variant="secondary">
            {t}
          </Badge>
        ))}
        {marks.map((m) => (
          <Badge key={m} variant="outline" data-testid={`note-mark-${m}`}>
            {MARK_LABEL[m]}
          </Badge>
        ))}
      </div>
    </Button>
  );
}
