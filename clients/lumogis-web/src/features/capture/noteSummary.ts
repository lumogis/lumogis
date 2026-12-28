// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the grid shows for one note (LUM-977 step 2b): a server note, a note kept on this device,
// or a server note with an unsent edit row. The display rule decides which side wins a field.

import type { CaptureListItem } from "../../api/captures";
import { isRowClean, NOTE_FIELD_KEYS, type DeviceNote, type NoteFields } from "../../pwa/captureOutbox";
import { parseChecklist } from "./noteChecklist";
import { linkHost } from "./noteLinks";

export type NoteMark = "not_synced" | "not_in_chat" | "catching_up" | "learned";

export interface NoteSummary {
  /** "srv:<id>" | "dev:<localId>" */
  key: string;
  /** "/capture/<id>" when a server id exists, else "/capture/device/<localId>" */
  href: string;
  title: string;
  text: string;
  url: string | null;
  tags: string[];
  /** server: attachment_count, plus the row's pending ones; device only: non-rejected attachments */
  attachmentCount: number;
  /** shown in the device section (no loaded server card for it) */
  device: boolean;
  /** the row is not clean (and not being sent right now) → "Not synced" */
  pending: boolean;
  inChat: boolean;
  pinned: boolean;
  recallState: "current" | "catching_up";
  /** Lumogis has learned from this note at least once (stays after an edit). */
  learned: boolean;
  /** The title of the first page read from a link in the note (LUM-1102), if any. */
  linkPageTitle: string | null;
  /** No link of the note was read and one failed for a reason other than the privacy level. */
  linkNotRead: boolean;
  updatedAt: string;
}

/**
 * Display rule (grid and editor): for each note field (`NOTE_FIELD_KEYS`), the row's value
 * when it differs from `base`, else the server's current value (or `base` when the server copy is
 * not loaded). A `null` base means nothing is known, so every row value is shown.
 */
export function applyDisplayRule(row: DeviceNote, server: Partial<NoteFields> | null): NoteFields {
  const base = row.base;
  const pick = <K extends keyof NoteFields>(k: K): NoteFields[K] => {
    if (!base) return row.fields[k];
    if (row.fields[k] !== base[k]) return row.fields[k];
    const s = server?.[k];
    return s !== undefined ? (s as NoteFields[K]) : base[k];
  };
  return Object.fromEntries(NOTE_FIELD_KEYS.map((k) => [k, pick(k)])) as unknown as NoteFields;
}

/** A pending row with a live lease is being sent right now: that is not "not synced". */
export function isRowPending(row: DeviceNote, now: number = Date.now()): boolean {
  if (isRowClean(row)) return false;
  const lease = row.sync_lease;
  const live = row.status === "syncing" && !!lease && lease.until > now;
  return !live;
}

export function fromServer(item: CaptureListItem, edit?: DeviceNote, now: number = Date.now()): NoteSummary {
  const server: NoteFields = {
    title: item.title ?? "",
    text: item.text ?? "",
    url: item.url ?? null,
    in_chat: item.in_chat,
    pinned: item.pinned ?? false,
  };
  const f = edit ? applyDisplayRule(edit, server) : server;
  const pendingMedia = edit ? edit.attachments.filter((a) => a.state === "pending").length : 0;
  return {
    key: `srv:${item.id}`,
    href: `/capture/${encodeURIComponent(item.id)}`,
    title: f.title,
    text: f.text,
    url: f.url,
    tags: edit?.tags ?? [],
    attachmentCount: item.attachment_count + pendingMedia,
    device: false,
    pending: edit ? isRowPending(edit, now) : false,
    inChat: f.in_chat,
    pinned: f.pinned,
    recallState: item.recall_state,
    learned: item.learned ?? false,
    linkPageTitle: item.link_page_title ?? null,
    linkNotRead: item.link_not_read ?? false,
    updatedAt: edit && edit.updated_at > item.updated_at ? edit.updated_at : item.updated_at,
  };
}

export function fromDevice(row: DeviceNote, now: number = Date.now()): NoteSummary {
  const f = row.fields;
  const id = row.server_capture_id;
  return {
    key: `dev:${row.local_capture_id}`,
    href: id ? `/capture/${encodeURIComponent(id)}` : `/capture/device/${encodeURIComponent(row.local_capture_id)}`,
    title: f.title,
    text: f.text,
    url: f.url,
    tags: row.tags ?? [],
    attachmentCount: row.attachments.filter((a) => a.state !== "rejected").length,
    device: true,
    pending: isRowPending(row, now),
    inChat: f.in_chat,
    pinned: f.pinned,
    recallState: "current",
    learned: false,
    linkPageTitle: null,
    linkNotRead: false,
    updatedAt: row.updated_at,
  };
}

/** What a note looks like: the cards on the grid and the frame around the open note share it. */
export const NOTE_SURFACE_CLASS = "rounded-lg border bg-card text-card-foreground shadow-xs";

/** The marks a card carries: Not synced, Not in chat (switched off), Not in chat yet (catching up), Learned. */
export function noteMarks(note: NoteSummary): NoteMark[] {
  const marks: NoteMark[] = [];
  if (note.pending) marks.push("not_synced");
  if (!note.inChat) marks.push("not_in_chat");
  else if (note.recallState === "catching_up") marks.push("catching_up");
  if (note.learned) marks.push("learned");
  return marks;
}

export const MARK_LABEL: Record<NoteMark, string> = {
  not_synced: "Not synced",
  not_in_chat: "Not in chat",
  catching_up: "Not in chat yet",
  learned: "Learned",
};

/** The first non-blank line, trimmed, at most 80 characters. */
export function firstLine(text: string): string {
  const line = text.split("\n").find((l) => l.trim().length > 0);
  return (line ?? "").trim().slice(0, 80);
}

/**
 * What a note is called on a card or in a search result: its title, else its first open
 * checklist item (or first line), else its link's host, else "Empty note".
 */
export function noteLabel(note: Pick<NoteSummary, "title" | "text" | "url">): string {
  const items = parseChecklist(note.text);
  const words = items ? ((items.find((i) => !i.checked) ?? items[0])?.text.slice(0, 80) ?? "") : firstLine(note.text);
  return note.title.trim() || words || (note.url ? linkHost(note.url) : "Empty note");
}

/** One row per server id: a pending row over a clean one, then the newest `updated_at`. */
export function pickRowPerServerId(rows: DeviceNote[]): Map<string, DeviceNote> {
  const out = new Map<string, DeviceNote>();
  for (const r of rows) {
    const id = r.server_capture_id;
    if (!id) continue;
    const cur = out.get(id);
    if (!cur) {
      out.set(id, r);
      continue;
    }
    const curPending = !isRowClean(cur);
    const rPending = !isRowClean(r);
    if (rPending !== curPending ? rPending : r.updated_at > cur.updated_at) out.set(id, r);
  }
  return out;
}

/**
 * The grid's two sections. In each, notes kept on this device without a loaded server card come
 * first, then server notes in server order.
 */
export function buildGridNotes(
  deviceNotes: DeviceNote[],
  serverNotes: CaptureListItem[],
  now: number = Date.now(),
): { pinned: NoteSummary[]; others: NoteSummary[] } {
  const rowByServer = pickRowPerServerId(deviceNotes);
  const seen = new Set<string>();
  const server: NoteSummary[] = [];
  for (const item of serverNotes) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    server.push(fromServer(item, rowByServer.get(item.id), now));
  }
  const device: NoteSummary[] = [];
  const shownServerIds = new Set<string>();
  for (const row of deviceNotes) {
    const sid = row.server_capture_id;
    if (!sid) {
      device.push(fromDevice(row, now));
      continue;
    }
    if (seen.has(sid) || shownServerIds.has(sid)) continue;
    if (rowByServer.get(sid) !== row) continue; // one card per server id
    shownServerIds.add(sid);
    device.push(fromDevice(row, now));
  }
  const all = [...device, ...server];
  return { pinned: all.filter((n) => n.pinned), others: all.filter((n) => !n.pinned) };
}
