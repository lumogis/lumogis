// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The notes list's query hook, its query keys and the two cache helpers every acknowledged save
// and delete goes through (LUM-977 step 2b).

import { useInfiniteQuery, type InfiniteData, type QueryClient } from "@tanstack/react-query";

import {
  listCaptures,
  type CaptureAttachmentSummary,
  type CaptureDetail,
  type CaptureListResponse,
} from "../../api/captures";
import type { ApiClient } from "../../api/client";
import { NOTE_FIELD_KEYS, type DeviceAttachment, type NoteFields } from "../../pwa/captureOutbox";
import { isTickOnlyChange } from "./noteChecklist";

/** A page of the grid; the route caps `limit` at 100, so the list pages by offset. */
export const NOTES_PAGE_SIZE = 30;

export const NOTES_LIST_KEY = ["captures", "list"] as const;
export const NOTES_SEARCH_KEY = ["captures", "search"] as const;
/** The Search page's newest few. Under the list's key, so what reads the list again reads these. */
export const NOTES_RECENT_KEY = [...NOTES_LIST_KEY, "recent"] as const;
export const OLDER_NOTES_KEY = ["captures", "older-notes"] as const;
export const noteDetailKey = (captureId: string): readonly ["captures", "detail", string] =>
  ["captures", "detail", captureId] as const;

type ListData = InfiniteData<CaptureListResponse, unknown>;

/**
 * The grid's server notes: offset paging (the route caps `limit` at 100), pinned first, then
 * newest edit. No status filter. `staleTime` keeps a return to the grid from refetching every loaded page.
 */
export function useNotesList(client: ApiClient) {
  return useInfiniteQuery({
    queryKey: NOTES_LIST_KEY,
    queryFn: ({ pageParam }) => listCaptures(client, { limit: NOTES_PAGE_SIZE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + p.captures.length, 0);
      return loaded < last.total && last.captures.length > 0 ? loaded : undefined;
    },
    staleTime: 30_000,
  });
}

/** The note is gone (deleted here or elsewhere): drop it from every cached page and its detail. */
export function removeNoteFromCaches(qc: QueryClient, captureId: string): void {
  const drop = (data: ListData | undefined): ListData | undefined => {
    if (!data?.pages) return data;
    return {
      ...data,
      pages: data.pages.map((p) => {
        const captures = p.captures.filter((c) => c.id !== captureId);
        return captures.length === p.captures.length ? p : { ...p, captures, total: Math.max(0, p.total - 1) };
      }),
    };
  };
  qc.setQueriesData<ListData>({ queryKey: NOTES_LIST_KEY }, drop);
  qc.setQueriesData<ListData>({ queryKey: NOTES_SEARCH_KEY }, drop);
  void qc.invalidateQueries({ queryKey: NOTES_SEARCH_KEY });
  void qc.invalidateQueries({ queryKey: NOTES_RECENT_KEY });
  qc.removeQueries({ queryKey: noteDetailKey(captureId) });
}

export interface NoteAck {
  serverId: string;
  sent: Partial<NoteFields>;
  attachments: DeviceAttachment[];
  /** Photos and recordings uploaded by this save (an upload is an edit: the note moves up). */
  uploadedNow: number;
}

function summaryOf(a: DeviceAttachment): CaptureAttachmentSummary {
  return {
    id: a.server_attachment_id as string,
    attachment_type: a.kind,
    mime_type: a.mime_type,
    size_bytes: a.size_bytes,
    created_at: a.created_at,
    processing_status: "stored",
  };
}

/** The fields a save sent, as the server's list and detail hold them. */
function sentFields(sent: Partial<NoteFields>) {
  return Object.fromEntries(
    NOTE_FIELD_KEYS.filter((k) => sent[k] !== undefined).map((k) => [k, sent[k]]),
  ) as Partial<NoteFields>;
}

/**
 * Whether the server moved the note's edit time for this save: words, title, link or an upload do;
 * a tick, a pin or the chat switch do not (migration 097's rule, mirrored here).
 */
function isEdit(ack: NoteAck, before: string): boolean {
  const { sent } = ack;
  if ((ack.uploadedNow ?? 0) > 0) return true;
  if (sent.title !== undefined || sent.url !== undefined) return true;
  return sent.text !== undefined && !isTickOnlyChange(before, sent.text);
}

/**
 * Write one acknowledged result into the caches, so no screen reads a stale copy of a note after
 * a save. The cached list row gets the fields that were sent and the attachment count. After an
 * edit it also gets a fresh `updated_at` and **moves to the top of its section** on page 1 (the
 * grid stays in order without a refetch); otherwise it stays where it is. A pin moves the note
 * between sections, so the list is read again. Search results are always read again. A cached
 * detail gets the sent fields and the uploaded attachments, and is invalidated when none is cached.
 */
export function writeAckToCaches(qc: QueryClient, ack: NoteAck): void {
  const uploaded = ack.attachments.filter((a) => a.state === "uploaded" && a.server_attachment_id);
  const now = new Date().toISOString();
  let readAgain = ack.sent.pinned !== undefined;

  qc.setQueriesData<ListData>({ queryKey: NOTES_LIST_KEY }, (data) => {
    if (!data?.pages?.length) return data;
    const found = data.pages.flatMap((p) => p.captures).find((c) => c.id === ack.serverId);
    if (!found) {
      // A note the cached list does not hold (a new note just created, or one on a page not
      // loaded) is picked up by the next read of the list.
      readAgain = true;
      return data;
    }
    const moves = ack.sent.pinned === undefined && isEdit(ack, found.text ?? "");
    const updated = {
      ...found,
      ...sentFields(ack.sent),
      attachment_count: Math.max(found.attachment_count, uploaded.length),
      ...(moves ? { updated_at: now } : {}),
    };
    if (!moves) {
      return {
        ...data,
        pages: data.pages.map((p) => ({
          ...p,
          captures: p.captures.map((c) => (c.id === ack.serverId ? updated : c)),
        })),
      };
    }
    const pages = data.pages.map((p) => ({ ...p, captures: p.captures.filter((c) => c.id !== ack.serverId) }));
    const first = pages[0]!.captures;
    // Top of the pinned notes, or just after the last of them.
    let at = 0;
    if (!updated.pinned) {
      while (at < first.length && first[at]!.pinned) at += 1;
      // A page of nothing but pinned notes does not say where the others begin.
      if (at > 0 && at === first.length) readAgain = true;
    }
    pages[0] = { ...pages[0]!, captures: [...first.slice(0, at), updated, ...first.slice(at)] };
    return { ...data, pages };
  });

  if (readAgain) void qc.invalidateQueries({ queryKey: NOTES_LIST_KEY });
  else void qc.invalidateQueries({ queryKey: NOTES_RECENT_KEY });
  void qc.invalidateQueries({ queryKey: NOTES_SEARCH_KEY });

  const detailKey = noteDetailKey(ack.serverId);
  const cached = qc.getQueryData<CaptureDetail>(detailKey);
  if (!cached) {
    void qc.invalidateQueries({ queryKey: detailKey });
    return;
  }
  // Only the server can say "changed since Lumogis learned from it": read a learned (or
  // learning) note again after a save that may have altered what Learn reads. Not `isEdit`:
  // a tick does not move the edit time, but it does change the words Learn reads.
  const { title, text, url } = ack.sent;
  const learnMayChange =
    (cached.learn_status ?? "never") !== "never" &&
    ([title, text, url].some((v) => v !== undefined) || (ack.uploadedNow ?? 0) > 0);
  const known = new Set(cached.attachments.map((a) => a.id));
  qc.setQueryData<CaptureDetail>(detailKey, {
    ...cached,
    ...sentFields(ack.sent),
    attachments: [...cached.attachments, ...uploaded.filter((a) => !known.has(a.server_attachment_id as string)).map(summaryOf)],
    ...(isEdit(ack, cached.text ?? "") ? { updated_at: now } : {}),
  });
  if (learnMayChange) void qc.invalidateQueries({ queryKey: detailKey });
}
