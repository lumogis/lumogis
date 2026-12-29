// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The composer's attachment chips (LUM-1017). A file goes `uploading` (with a percent)
// -> `reading` (Core reads it straight away) -> `ready`, or `failed`. One timer polls
// every reading chip: every second for the first 10 seconds, then every 3 seconds.
//
// Member boundary (LUM-886, ADR 242): chip state lives only in React state. It never
// touches localStorage, sessionStorage or IndexedDB, so it needs no entry in the storage
// inventory. A sign-out unmounts the chat page, and the unmount step below aborts uploads
// in flight, stops polling and revokes previews. Rows Core holds for chips that were never
// sent are swept after 24 hours.
//
// Chips belong to the saved chat they were added in, and wait there while another chat is
// open (LUM-1191). `chatId: null` is the new chat, whichever one is open: a new chat's id is
// thrown away when it is left, so files kept under it could not be reached again.
//
// A Library chip (LUM-1030, `addLibrary`) is a document already in the Library, attached by
// id: it holds no file and no preview, and is ready as soon as Core answers.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  attachLibraryDocument,
  attachmentErrorCode,
  deleteChatAttachment,
  getChatAttachment,
  messageForAttachmentError,
  retryChatAttachment,
  uploadChatAttachment,
  type ChatAttachment,
  type IngestLimits,
  type MessageAttachment,
} from "../../../api/chatAttachments";
import { ApiError, type ApiClient } from "../../../api/client";
import { randomUuid } from "../../../util/uuid";
import { readFailedLabel } from "./copy";

export type ChipPhase = "uploading" | "reading" | "ready" | "failed";

export interface AttachmentChip {
  localId: string;
  /** The saved chat the chip waits in; `null` = the new chat. */
  chatId: string | null;
  /** The picked file; a Library chip has none. */
  file?: File;
  /** The Library document a Library chip stands for (`file_index.id`). */
  documentId?: number;
  name: string;
  size: number;
  isImage: boolean;
  phase: ChipPhase;
  /** Upload progress, 0-100. */
  pct: number;
  /** The sentence shown on a failed chip. */
  error?: string;
  /** A failed chip Retry can help: a read that failed or was interrupted, or an upload that never arrived. */
  retryable: boolean;
  /** Turned away in the browser before any upload (too many, wrong type, too big). */
  refused?: boolean;
  attachmentId?: string;
  /** A local object URL for a thumbnail; never sent anywhere. */
  previewUrl?: string;
  info?: ChatAttachment;
}

const DEFAULT_MAX_FILES = 10;
const POLL_FAST_MS = 1000;
const POLL_SLOW_MS = 3000;
const POLL_FAST_WINDOW_MS = 10_000;

function suffixOf(name: string): string {
  const i = name.lastIndexOf(".");
  return i >= 0 ? name.slice(i).toLowerCase() : "";
}

function isImageFile(file: File, limits: IngestLimits | null | undefined): boolean {
  if (file.type.startsWith("image/")) return true;
  return limits?.image_extensions.includes(suffixOf(file.name)) ?? false;
}

function tooManyFiles(max: number): string {
  return `You can attach up to ${max} files to a message.`;
}

/** Why the browser turns a file away before uploading it, or null. Without limits, only Core decides. */
function refusal(file: File, kept: number, limits: IngestLimits | null | undefined): string | null {
  const max = limits?.max_attachments_per_message ?? DEFAULT_MAX_FILES;
  if (kept >= max) return tooManyFiles(max);
  if (limits === null || limits === undefined) return null;
  const image = isImageFile(file, limits);
  const known =
    image || limits.document_extensions.includes(suffixOf(file.name)) || limits.image_extensions.includes(suffixOf(file.name));
  if (!known) return messageForAttachmentError(new ApiError(415, "unsupported_type"), limits);
  if (file.size === 0) return messageForAttachmentError(new ApiError(422, "file_required"), limits);
  if (file.size > (image ? limits.max_image_bytes : limits.max_file_bytes)) {
    return messageForAttachmentError(new ApiError(413, "file_too_large"), limits);
  }
  return null;
}

/** What a chip becomes when Core reports the attachment's state. */
function fromInfo(info: ChatAttachment): Partial<AttachmentChip> {
  const base = { attachmentId: info.attachment_id, info, pct: 100 };
  if (info.status === "ready") return { ...base, phase: "ready", error: undefined, retryable: false };
  if (info.status === "failed") {
    return { ...base, phase: "failed", error: readFailedLabel(info.error), retryable: info.error !== "storage_missing" };
  }
  return { ...base, phase: "reading", error: undefined, retryable: false };
}

function isAbort(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

export interface ChatAttachmentsApi {
  /** The open chat's chips. Every call below that names no chip works on these only. */
  chips: AttachmentChip[];
  add(files: File[]): void;
  /** Attach a document that is already in the Library (no upload; ready when Core answers). */
  addLibrary(documentId: number): void;
  remove(localId: string): void;
  retry(localId: string): void;
  /** Core's ids of the chips that are ready, in order. */
  readyIds(): string[];
  /** The ready chips as a sent message shows them (the Library link is not known yet). */
  readyAttachments(): MessageAttachment[];
  /** Names of the chips still uploading or being read. */
  pending(): string[];
  /** Names of the chips that failed (to be removed or retried before sending). */
  failed(): string[];
  /**
   * The message is on its way: empty the composer's chips and hand them back. Core keeps the
   * rows (the turn binds them), so nothing is deleted. Give them to `restore` if the send
   * fails before Core saves the turn, or to `release` when it is saved.
   */
  clearAfterSend(): AttachmentChip[];
  /** Put them back where `chatId` says: the chat of the send, or `null`. Without it, the open one. */
  restore(chips: AttachmentChip[], chatId?: string | null): void;
  /** The new chat was saved as `chatId`: its chips go with it. */
  adopt(chatId: string): void;
  /** `chatId` was deleted while open: its chips go to the new chat. */
  orphan(chatId: string): void;
  /** `chatId` was deleted while another chat was open: its chips are removed. */
  discard(chatId: string): void;
  /** Revoke the previews of chips that will not come back. */
  release(chips: AttachmentChip[]): void;
  /** Core said these were not ready after all: read them again, and wait. */
  markReading(ids: readonly string[]): void;
}

export function useChatAttachments(
  client: ApiClient,
  limits: IngestLimits | null | undefined,
  openChatId: string | null = null,
): ChatAttachmentsApi {
  const [chips, setChips] = useState<AttachmentChip[]>([]);
  const openChatRef = useRef(openChatId);
  openChatRef.current = openChatId;
  const openChips = useCallback(
    (): AttachmentChip[] => chipsRef.current.filter((c) => c.chatId === openChatRef.current),
    [],
  );
  const chipsRef = useRef<AttachmentChip[]>(chips);
  const limitsRef = useRef(limits);
  limitsRef.current = limits;
  const controllers = useRef(new Map<string, AbortController>());
  const detached = useRef(new Set<AttachmentChip>());

  const commit = useCallback((next: AttachmentChip[]): void => {
    chipsRef.current = next;
    setChips(next);
  }, []);

  /** Change one chip, unless it was removed or `only` says it moved on. */
  const patch = useCallback(
    (localId: string, partial: Partial<AttachmentChip>, only?: (c: AttachmentChip) => boolean): void => {
      const cur = chipsRef.current;
      const chip = cur.find((c) => c.localId === localId);
      if (!chip || (only && !only(chip))) return;
      commit(cur.map((c) => (c.localId === localId ? { ...c, ...partial } : c)));
    },
    [commit],
  );

  const revoke = useCallback((list: readonly AttachmentChip[]): void => {
    for (const c of list) {
      if (c.previewUrl) URL.revokeObjectURL(c.previewUrl);
      detached.current.delete(c);
    }
  }, []);

  const startUpload = useCallback(
    (localId: string, file: File): void => {
      const controller = new AbortController();
      controllers.current.set(localId, controller);
      patch(localId, { phase: "uploading", pct: 0, error: undefined, retryable: false });
      uploadChatAttachment(client, file, {
        signal: controller.signal,
        onProgress: (loaded, total) => patch(localId, { pct: total > 0 ? Math.round((loaded / total) * 100) : 0 }),
      })
        .then((info) => patch(localId, fromInfo(info)))
        .catch((err: unknown) => {
          if (isAbort(err)) return;
          // A refusal (too big, wrong type, full) will not change by trying again; a lost
          // connection or a server error may.
          const retryable = !(err instanceof ApiError) || err.status === 0 || err.status >= 500;
          patch(localId, { phase: "failed", error: messageForAttachmentError(err, limitsRef.current), retryable });
        })
        .finally(() => {
          controllers.current.delete(localId);
        });
    },
    [client, patch],
  );

  const postLibrary = useCallback(
    (localId: string, documentId: number): void => {
      patch(localId, { phase: "uploading", pct: 0, error: undefined, retryable: false });
      attachLibraryDocument(client, documentId)
        .then((info) =>
          patch(localId, { ...fromInfo(info), name: info.filename, isImage: info.kind === "image" }),
        )
        .catch((err: unknown) => {
          // A Retry can only help when Core was unreachable or failed, or the document is still
          // being read; not found, a duplicate and a full queue will answer the same again.
          const code = err instanceof ApiError ? attachmentErrorCode(err) : null;
          const retryable =
            !(err instanceof ApiError) ||
            err.status === 0 ||
            err.status >= 500 ||
            (err.status === 409 && code === "document_not_indexed");
          patch(localId, { phase: "failed", error: messageForAttachmentError(err, limitsRef.current), retryable });
        });
    },
    [client, patch],
  );

  const addLibrary = useCallback(
    (documentId: number): void => {
      const cur = chipsRef.current;
      const here = openChips();
      if (here.some((c) => c.documentId === documentId)) return;
      const max = limitsRef.current?.max_attachments_per_message ?? DEFAULT_MAX_FILES;
      const kept = here.filter((c) => c.refused !== true).length;
      const chip: AttachmentChip = {
        localId: randomUuid(),
        chatId: openChatRef.current,
        documentId,
        name: "Library document",
        size: 0,
        isImage: false,
        phase: kept >= max ? "failed" : "uploading",
        pct: 0,
        retryable: false,
        ...(kept >= max ? { error: tooManyFiles(max), refused: true } : {}),
      };
      commit([...cur, chip]);
      if (kept < max) postLibrary(chip.localId, documentId);
    },
    [commit, openChips, postLibrary],
  );

  const add = useCallback(
    (files: File[]): void => {
      if (files.length === 0) return;
      let next = chipsRef.current;
      let kept = openChips().filter((c) => c.refused !== true).length;
      const toUpload: AttachmentChip[] = [];
      for (const file of files) {
        const isImage = isImageFile(file, limitsRef.current);
        const reason = refusal(file, kept, limitsRef.current);
        const chip: AttachmentChip = {
          localId: randomUuid(),
          chatId: openChatRef.current,
          file,
          name: file.name,
          size: file.size,
          isImage,
          phase: reason === null ? "uploading" : "failed",
          pct: 0,
          retryable: false,
          ...(reason !== null ? { error: reason, refused: true } : {}),
          ...(reason === null && isImage && typeof URL.createObjectURL === "function"
            ? { previewUrl: URL.createObjectURL(file) }
            : {}),
        };
        next = [...next, chip];
        if (reason === null) {
          kept += 1;
          toUpload.push(chip);
        }
      }
      commit(next);
      for (const chip of toUpload) startUpload(chip.localId, chip.file!);
    },
    [commit, openChips, startUpload],
  );

  const remove = useCallback(
    (localId: string): void => {
      const chip = chipsRef.current.find((c) => c.localId === localId);
      if (!chip) return;
      controllers.current.get(localId)?.abort();
      controllers.current.delete(localId);
      commit(chipsRef.current.filter((c) => c.localId !== localId));
      revoke([chip]);
      // Never sent, so Core may delete it. A 409 (already on a message) or 404 (gone) is fine.
      if (chip.attachmentId) void deleteChatAttachment(client, chip.attachmentId).catch(() => undefined);
    },
    [client, commit, revoke],
  );

  const retry = useCallback(
    (localId: string): void => {
      const chip = chipsRef.current.find((c) => c.localId === localId);
      if (!chip || chip.phase !== "failed" || !chip.retryable) return;
      if (chip.attachmentId === undefined) {
        if (chip.documentId !== undefined) postLibrary(localId, chip.documentId);
        else if (chip.file) startUpload(localId, chip.file);
        return;
      }
      patch(localId, { phase: "reading", error: undefined, retryable: false });
      retryChatAttachment(client, chip.attachmentId)
        .then((info) => patch(localId, fromInfo(info)))
        .catch((err: unknown) => {
          patch(localId, { phase: "failed", error: messageForAttachmentError(err, limitsRef.current), retryable: true });
        });
    },
    [client, patch, postLibrary, startUpload],
  );

  const markReading = useCallback(
    (ids: readonly string[]): void => {
      commit(
        chipsRef.current.map((c) =>
          c.phase === "ready" &&
          (ids.length === 0
            ? c.chatId === openChatRef.current
            : c.attachmentId !== undefined && ids.includes(c.attachmentId))
            ? { ...c, phase: "reading" as const }
            : c,
        ),
      );
    },
    [commit],
  );

  // One timer for every reading chip.
  const anyReading = chips.some((c) => c.phase === "reading" && c.attachmentId !== undefined);
  useEffect(() => {
    if (!anyReading) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const startedAt = Date.now();
    const schedule = (): void => {
      timer = setTimeout(() => void tick(), Date.now() - startedAt < POLL_FAST_WINDOW_MS ? POLL_FAST_MS : POLL_SLOW_MS);
    };
    const tick = async (): Promise<void> => {
      const targets = chipsRef.current.filter((c) => c.phase === "reading" && c.attachmentId !== undefined);
      await Promise.all(
        targets.map(async (c) => {
          try {
            const info = await getChatAttachment(client, c.attachmentId!);
            if (!cancelled) patch(c.localId, fromInfo(info), (now) => now.phase === "reading");
          } catch (err) {
            // A lost poll is tried again; a row that is gone will not come back.
            if (!cancelled && err instanceof ApiError && err.status === 404) {
              patch(c.localId, { phase: "failed", error: readFailedLabel("storage_missing"), retryable: false });
            }
          }
        }),
      );
      if (!cancelled) schedule();
    };
    schedule();
    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [anyReading, client, patch]);

  // Leaving the page: abort uploads, drop previews. Unsent rows are left for Core's 24 h sweep.
  useEffect(() => {
    const live = controllers.current;
    const held = detached.current;
    return () => {
      for (const c of live.values()) c.abort();
      live.clear();
      for (const c of chipsRef.current) if (c.previewUrl) URL.revokeObjectURL(c.previewUrl);
      for (const c of held) if (c.previewUrl) URL.revokeObjectURL(c.previewUrl);
      held.clear();
    };
  }, []);

  /** Move the chips of one chat to another. */
  const rekey = useCallback(
    (from: string | null, to: string | null): void => {
      if (!chipsRef.current.some((c) => c.chatId === from)) return;
      commit(chipsRef.current.map((c) => (c.chatId === from ? { ...c, chatId: to } : c)));
    },
    [commit],
  );

  return useMemo<ChatAttachmentsApi>(
    () => ({
      chips: chips.filter((c) => c.chatId === openChatId),
      add,
      addLibrary,
      remove,
      retry,
      readyIds: () => openChips().filter((c) => c.phase === "ready" && c.attachmentId).map((c) => c.attachmentId!),
      readyAttachments: () =>
        openChips()
          .filter((c) => c.phase === "ready" && c.attachmentId)
          .map((c) => ({
            attachment_id: c.attachmentId!,
            filename: c.info?.filename ?? c.name,
            kind: c.info?.kind ?? (c.isImage ? "image" : "document"),
            ...(c.documentId !== undefined
              ? { document_id: c.documentId, library: "kept" as const, source: "library" as const }
              : { document_id: null, library: "filing" as const, source: "upload" as const }),
          })),
      pending: () => openChips().filter((c) => c.phase === "uploading" || c.phase === "reading").map((c) => c.name),
      failed: () => openChips().filter((c) => c.phase === "failed").map((c) => c.name),
      clearAfterSend: () => {
        const held = openChips();
        for (const c of held) detached.current.add(c);
        commit(chipsRef.current.filter((c) => !held.includes(c)));
        return held;
      },
      restore: (back, chatId = openChatRef.current) => {
        for (const c of back) detached.current.delete(c);
        const present = new Set(chipsRef.current.map((c) => c.localId));
        const returned = back.filter((c) => !present.has(c.localId)).map((c) => ({ ...c, chatId }));
        commit([...returned, ...chipsRef.current]);
      },
      adopt: (chatId) => rekey(null, chatId),
      orphan: (chatId) => rekey(chatId, null),
      discard: (chatId) => {
        for (const c of chipsRef.current.filter((x) => x.chatId === chatId)) remove(c.localId);
      },
      release: revoke,
      markReading,
    }),
    [chips, openChatId, openChips, add, addLibrary, remove, retry, commit, rekey, revoke, markReading],
  );
}
