// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The quick editor (LUM-977 step 2b): an optional title, the body with the cursor in it, no field
// labels and no Save button. The note saves itself through the note engine (words to the device
// row after 300 ms, to the server 1.5 s after typing stops, and on Back). A bar under the note adds
// photos and voice before any words exist. Everything typed, photographed or recorded is written to
// the device first (P0); the editor never sends note content itself.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pin, PinOff } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import {
  deleteCaptureAttachment,
  describeCaptureError,
  getCapture,
  transcribeCapture,
  type CaptureDetail,
} from "../../api/captures";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { InfoTip } from "../../components/page/InfoTip";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import type { DescribedError } from "../../copy/errors";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import { notifyDone } from "../../copy/feedback";
import { downloadBlob } from "../../lib/downloadBlob";
import {
  addDeviceAttachment,
  CaptureOutboxError,
  discardOutboxItem,
  isRowClean,
  outboxErrorToMessage,
  type NoteFields,
  type RowIdentity,
} from "../../pwa/captureOutbox";
import { requestCaptureSync } from "../../pwa/useCaptureOutboxAutoSync";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { randomUuid } from "../../util/uuid";
import { ChecklistEditor } from "./ChecklistEditor";
import { LEAVE_UNSAVED, setMemoryOnly, trackStoring } from "./memoryOnlyNotes";
import { checklistToText, isChecklistText, textToChecklist } from "./noteChecklist";
import { NOTE_SURFACE_CLASS } from "./noteSummary";
import { useNoteAutosave, type NoteEngine, type NoteEngineState } from "./noteAutosave";
import { buildEngineDeps, noteEngineOptions, useDeviceRow } from "./noteEditorSupport";
import { NoteAttachments } from "./NoteAttachments";
import type { AttachmentItem, MemoryItem } from "./noteAttachmentItems";
import { NoteChatSwitch } from "./NoteChatSwitch";
import { NoteLearnControl } from "./NoteLearnControl";
import { NoteLinkPages } from "./NoteLinkPages";
import { audioRefusal, imageRefusal } from "./noteMedia";
import { safeHttpUrl } from "../../util/safeHttpUrl";
import { findLinks, linkHost } from "./noteLinks";
import { VoiceRecorderBar, type VoiceRecorderHandle } from "./VoiceRecorderBar";
import { takeKeyboardFocus } from "./plusFocus";
import { MAX_CAPTURE_TEXT, MAX_CAPTURE_TITLE } from "./sharePrefill";
import {
  NOTES_LIST_KEY,
  NOTES_SEARCH_KEY,
  noteDetailKey,
  removeNoteFromCaches,
  writeAckToCaches,
} from "./useNotesList";

export interface EditorInit {
  localId: string;
  identity: RowIdentity;
  fields: NoteFields;
  /** A note opened new in this editor session (a share seed in `fields` counts as a change). */
  isNew: boolean;
}

export interface NoteEditorProps {
  init: EditorInit;
  ownerId: string;
  /** A server note whose fresh read said 404: send the row once so the engine reaches `gone`. */
  probeGone?: boolean;
  /** The engine wrote (or found) its row: the page swaps `/capture/new` for the device URL. */
  onRowWritten: (localId: string) => void;
  /** The note reached the server (by this engine or another sender): the page swaps the URL. */
  onServerId: (serverId: string) => void;
  /** "Save as a new note": the editor re-keys to the new row. */
  onForked: (newLocalId: string) => void;
}

const CONNECTION_COPY = "Needs a connection.";
const TOO_LONG_FOR_LIST_COPY = "This note is too long to turn into a checklist.";
const DEVICE_COPY = "Saved on this device. It uploads when Lumogis can reach your server.";
const TRANSCRIBE_WINDOW_MS = 3 * 60_000;
const CATCHUP_WINDOW_MS = 5 * 60_000;
/** The empty body is four lines tall (`min-h-24`); it grows with the text. */
const BODY_MIN_PX = 96;

function plain(message: string): DescribedError {
  return { message, details: null, code: null, status: null };
}

/** Back closes the editor: one step back when the app has history, else the grid. */
function hasAppHistory(): boolean {
  const idx = (window.history.state as { idx?: number } | null)?.idx;
  return typeof idx === "number" && idx > 0;
}

function statusLine(state: NoteEngineState | null, online: boolean, rejected: boolean): string {
  if (!state) return "";
  switch (state.status) {
    case "idle":
      return "";
    case "suspended":
      return "Deleting…";
    case "error":
      return state.error ?? "Couldn't save this note.";
    case "saved":
      return rejected ? "Saved. A photo or recording couldn't be added." : "Saved";
    default:
      // unsaved, on_device, saving
      if (!online || (state.status === "on_device" && state.retrying)) return DEVICE_COPY;
      return "Saving…";
  }
}

function pollInterval(
  d: CaptureDetail | undefined,
  awaiting: () => boolean,
  catchingUp: () => boolean,
  linksWaiting: () => boolean,
): number | false {
  if (!d) return false;
  if (awaiting() || d.learn_status === "learning") return 3000;
  // A page is being read: the server says so (`links_pending`), or a row still waits for a short
  // while after the editor first saw it (a job that died ends `links_pending`, so this stops).
  if (d.links_pending || (d.links?.some((l) => l.state === "waiting") && linksWaiting())) return 5000;
  if (d.recall_state === "catching_up" && catchingUp()) return 15_000;
  return false;
}

/** How long the editor keeps polling for a link row that still waits, with no job pending. */
// Longer than the server's DEAD_GRACE_SECONDS (120 s) plus two polls, so the last poll
// sees a dead job read as "failed" instead of leaving "Reading the page…" on screen.
const LINK_POLL_WINDOW_MS = 2 * 60_000 + 2 * 5_000;

/** The links a note holds, as the server counts them: the URL field, then the text's links. */
function linkSetKey(url: string | null, text: string): string {
  const field = safeHttpUrl(url);
  return JSON.stringify([field, ...findLinks(text)]);
}

export function NoteEditor({
  init,
  ownerId,
  probeGone = false,
  onRowWritten,
  onServerId,
  onForked,
}: NoteEditorProps): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const online = useOnlineStatus();
  const { confirm, dialog } = useConfirm();

  const [fields, setFields] = useState<NoteFields>(init.fields);
  const fieldsRef = useRef(fields);
  fieldsRef.current = fields;
  // The kind of note on screen: held here, so an empty note can be a list before its first item.
  const [checklist, setChecklist] = useState(() => isChecklistText(init.fields.text));
  const [listAsked, setListAsked] = useState(false);
  // A new note has no cached detail; asking to learn needs one to follow.
  const [learnAsked, setLearnAsked] = useState(false);
  const [memoryItems, setMemoryItems] = useState<MemoryItem[]>([]);
  // Beside the state: Back can add one (a recording it keeps) and ask about it in the same call.
  const memoryRef = useRef<MemoryItem[]>([]);
  const updateMemory = useCallback((change: (items: MemoryItem[]) => MemoryItem[]): void => {
    memoryRef.current = change(memoryRef.current);
    setMemoryItems(memoryRef.current);
  }, []);
  // Photos and recordings on their way into storage: each may yet exist only here.
  const storingRef = useRef(new Set<Promise<void>>());
  const leavingRef = useRef(false);
  const mountedRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const [actionError, setActionError] = useState<DescribedError | null>(null);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [transcribingId, setTranscribingId] = useState<string | null>(null);
  const bodyRef = useRef<HTMLTextAreaElement | null>(null);
  const barRef = useRef<VoiceRecorderHandle | null>(null);
  const serverIdRef = useRef<string | undefined>(init.identity.serverCaptureId);

  const cb = useRef({ onRowWritten, onServerId, onForked });
  cb.current = { onRowWritten, onServerId, onForked };

  const { engine, state } = useNoteAutosave(
    () => ({
      init: { localId: init.localId, identity: init.identity, fields: init.fields, isNew: init.isNew },
      deps: buildEngineDeps(client, ownerId, {
        onAcked: (ack) => writeAckToCaches(qc, ack),
        onServerId: (id) => {
          serverIdRef.current = id;
          cb.current.onServerId(id);
        },
        onDeleted: (id) => removeNoteFromCaches(qc, id),
      }),
      opts: noteEngineOptions(),
    }),
    init.localId,
  );
  const engineRef = useRef<NoteEngine | null>(null);
  engineRef.current = engine;
  const serverId = state?.serverId ?? init.identity.serverCaptureId;
  if (serverId) serverIdRef.current = serverId;

  // Anything typed before the engine existed (the very first render) goes in now.
  useEffect(() => {
    if (engine) engine.change(fieldsRef.current);
  }, [engine]);

  // T2: the cursor is in the body on a new note (focus moves from the + proxy).
  useEffect(() => {
    if (init.isNew) takeKeyboardFocus(bodyRef.current);
  }, [init.isNew]);

  // The URL follows the note: device URL once the row exists.
  useEffect(() => {
    if (state?.rowWritten && init.isNew) cb.current.onRowWritten(init.localId);
  }, [state?.rowWritten, init.isNew, init.localId]);

  // A server note whose fresh read said 404 and that has unsent content: let the engine find out.
  useEffect(() => {
    if (engine && probeGone) void engine.flush();
  }, [engine, probeGone]);

  // A note waiting on this device (an Android share, LUM-978) goes up when it is opened: auto-sync
  // leaves an open note to its editor.
  const waiting = !init.isNew && !init.identity.serverCaptureId;
  useEffect(() => {
    if (engine && waiting) void engine.flush();
  }, [engine, waiting]);

  // Auto-grow the body.
  useEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(el.scrollHeight, BODY_MIN_PX)}px`;
  }, [fields.text, checklist]);

  const row = useDeviceRow(init.localId, ownerId);

  const links = useMemo(() => findLinks(fields.text), [fields.text]);
  const fieldUrl = safeHttpUrl(fields.url);

  // --- the detail (attachments, transcripts, chat state) ---------------------------------
  const detailKey = noteDetailKey(serverId ?? "none");
  const cachedDetail = serverId ? qc.getQueryData<CaptureDetail>(detailKey) : undefined;
  const hasUploadedAudio = !!row?.attachments.some((a) => a.kind === "audio" && a.state === "uploaded");
  const deadlines = useRef(new Map<string, number>());
  const catchUpDeadline = useRef(0);
  const linkWaitSince = useRef(0);
  const [, setTick] = useState(0);
  const awaitingNow = (): boolean => {
    const now = Date.now();
    for (const t of deadlines.current.values()) if (t > now) return true;
    return false;
  };
  const detailQ = useQuery({
    queryKey: detailKey,
    queryFn: () => getCapture(client, serverId as string),
    // A note that shows a link needs its detail too: the pages read from its links are there.
    enabled:
      !!serverId &&
      online &&
      (!!cachedDetail || hasUploadedAudio || learnAsked || !!fieldUrl || links.length > 0),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchInterval: (q) =>
      pollInterval(
        q.state.data,
        awaitingNow,
        () => Date.now() < catchUpDeadline.current,
        () => {
          if (linkWaitSince.current === 0) linkWaitSince.current = Date.now();
          return Date.now() - linkWaitSince.current < LINK_POLL_WINDOW_MS;
        },
      ),
  });
  const detail = detailQ.data ?? cachedDetail;

  // After a save that changed the note's links (not any other word), read the detail once, so a
  // fresh `links_pending` is seen and the poll starts. A brand-new note starts this on the first
  // save that returns an id (its create answers `CaptureCreated`, not the detail).
  const savedLinkSet = useRef<string | null>(null);
  useEffect(() => {
    if (state?.status !== "saved" || !serverId) return;
    const now = linkSetKey(fieldsRef.current.url, fieldsRef.current.text);
    const before = savedLinkSet.current;
    savedLinkSet.current = now;
    if (before !== null && before !== now) {
      linkWaitSince.current = 0;
      void qc.invalidateQueries({ queryKey: detailKey });
    } else if (before === null && now !== linkSetKey(null, "")) {
      // The first save of this editor carried links: follow them.
      linkWaitSince.current = 0;
      void qc.invalidateQueries({ queryKey: detailKey });
    }
  }, [state?.status, serverId, detailKey, qc]);

  useEffect(() => {
    if (detail?.recall_state === "catching_up" && catchUpDeadline.current === 0) {
      catchUpDeadline.current = Date.now() + CATCHUP_WINDOW_MS;
    }
    if (detail?.recall_state !== "catching_up") catchUpDeadline.current = 0;
  }, [detail?.recall_state]);

  // A Learn that just finished: the grid's "Learned" mark is on the list row.
  // NOTE (LUM-977): only while this editor is open. A member who leaves at once sees the
  // mark at the list's next read.
  const learnedAt = detail?.learned_at;
  const seenLearnedAt = useRef(learnedAt);
  useEffect(() => {
    if (learnedAt && learnedAt !== seenLearnedAt.current) {
      void qc.invalidateQueries({ queryKey: NOTES_LIST_KEY });
      void qc.invalidateQueries({ queryKey: NOTES_SEARCH_KEY });
    }
    seenLearnedAt.current = learnedAt;
  }, [learnedAt, qc]);

  // A recording uploaded in this session has no transcript row until the server finishes: poll for
  // it for three minutes, then say there is none yet.
  useEffect(() => {
    let next: number | null = null;
    for (const a of row?.attachments ?? []) {
      if (a.kind !== "audio" || a.state !== "uploaded" || !a.server_attachment_id) continue;
      const has = detail?.transcripts?.some((t) => t.attachment_id === a.server_attachment_id);
      if (has) {
        deadlines.current.delete(a.server_attachment_id);
        continue;
      }
      if (!deadlines.current.has(a.server_attachment_id)) {
        deadlines.current.set(a.server_attachment_id, Date.now() + TRANSCRIBE_WINDOW_MS);
      }
    }
    const now = Date.now();
    for (const t of deadlines.current.values()) if (t > now && (next === null || t < next)) next = t;
    if (next === null) return;
    const h = setTimeout(() => setTick((n) => n + 1), next - now + 20);
    return () => clearTimeout(h);
  }, [row?.attachments, detail?.transcripts]);

  const awaitingIds = new Set<string>();
  {
    const now = Date.now();
    for (const [id, t] of deadlines.current) if (t > now) awaitingIds.add(id);
  }

  // --- guards ---------------------------------------------------------------------------
  const memoryOnly = memoryItems.length > 0 || (state?.status === "error" && !state.gone);
  useEffect(() => {
    const unsaved = state?.status === "unsaved" || memoryOnly;
    if (!unsaved) return;
    const warn = (e: BeforeUnloadEvent): void => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [state?.status, memoryOnly]);

  // LUM-1191: sign-out asks too while such an item exists only here.
  const holdsMemory = memoryItems.length > 0;
  useEffect(() => {
    if (!holdsMemory) return;
    setMemoryOnly(init.localId, true);
    return () => setMemoryOnly(init.localId, false);
  }, [holdsMemory, init.localId]);

  /** True when nothing would be lost, or the member says to lose it. */
  const mayLoseMemory = async (): Promise<boolean> => {
    // A second press while waiting here does nothing.
    if (leavingRef.current) return false;
    leavingRef.current = true;
    try {
      while (storingRef.current.size > 0) await Promise.all(storingRef.current);
      // Left by another way while waiting: nothing to ask, and nowhere to go from here.
      if (!mountedRef.current) return false;
      return memoryRef.current.length === 0 || (await confirm({ ...LEAVE_UNSAVED }));
    } finally {
      leavingRef.current = false;
    }
  };

  // --- edits ----------------------------------------------------------------------------
  const apply = useCallback(
    (patch: Partial<NoteFields>): void => {
      const next = { ...fieldsRef.current, ...patch };
      fieldsRef.current = next;
      setFields(next);
      engineRef.current?.change(next);
    },
    [],
  );

  const setInChat = (on: boolean): void => {
    const next = { ...fieldsRef.current, in_chat: on };
    fieldsRef.current = next;
    setFields(next);
    engineRef.current?.setInChat(on);
  };

  const setPinned = (on: boolean): void => {
    const next = { ...fieldsRef.current, pinned: on };
    fieldsRef.current = next;
    setFields(next);
    engineRef.current?.setPinned(on);
  };

  const showCheckboxes = (): void => {
    const list = textToChecklist(fieldsRef.current.text);
    if (list.length > MAX_CAPTURE_TEXT) {
      setActionError(plain(TOO_LONG_FOR_LIST_COPY));
      return;
    }
    setActionError(null);
    apply({ text: list });
    setListAsked(true);
    setChecklist(true);
  };

  const hideCheckboxes = (): void => {
    apply({ text: checklistToText(fieldsRef.current.text) });
    setChecklist(false);
  };

  const addMedia = async (blob: Blob, kind: "image" | "audio", mime: string): Promise<void> => {
    const eng = engineRef.current;
    if (!eng) return;
    setMediaError(null);
    const storing = eng.addAttachment(blob, kind, mime).catch((e: unknown) => {
      updateMemory((m) => [
        ...m,
        { id: randomUuid(), blob, kind, mimeType: mime, reason: outboxErrorToMessage(e) },
      ]);
      // At once, for a sign-out or navigation that waits for this; the effect above runs later.
      if (mountedRef.current) setMemoryOnly(init.localId, true);
    });
    storingRef.current.add(storing);
    trackStoring(storing);
    await storing;
    storingRef.current.delete(storing);
  };

  const onPhotos = (files: File[]): void => {
    for (const f of files) {
      const refusal = imageRefusal(f);
      if (refusal) {
        setMediaError(refusal);
        continue;
      }
      void addMedia(f, "image", f.type.split(";", 1)[0]!.trim().toLowerCase());
    }
  };
  const onAudioFile = (file: File, mime: string | null): void => {
    const refusal = audioRefusal(file);
    if (!mime || refusal) {
      setMediaError(refusal ?? "This audio type can't be added. Use WebM, M4A, MP3 or WAV.");
      return;
    }
    void addMedia(file, "audio", mime);
  };
  const onRecording = (blob: Blob, mime: string): Promise<void> => addMedia(blob, "audio", mime);

  // The editor was left while recording by an exit nothing can intercept: keep the recording in
  // the row (a row write only), under the editor's own member.
  const onAbandoned = (blob: Blob, mime: string): void => {
    const identity: RowIdentity = {
      ...init.identity,
      serverCaptureId: serverIdRef.current ?? init.identity.serverCaptureId,
    };
    void addDeviceAttachment(init.localId, ownerId, blob, "audio", mime, identity)
      .then(() => requestCaptureSync())
      .catch(() => undefined);
  };

  // --- attachments ----------------------------------------------------------------------
  const removeItem = async (item: AttachmentItem): Promise<void> => {
    const ok = await confirm({
      title: item.kind === "image" ? "Remove this photo?" : "Remove this recording?",
      confirmLabel: "Remove",
    });
    if (!ok) return;
    setActionError(null);
    try {
      if (item.local) {
        await engineRef.current?.removeAttachment(item.local.local_attachment_id);
      } else if (item.serverAttachmentId && serverId) {
        try {
          await deleteCaptureAttachment(client, serverId, item.serverAttachmentId);
        } catch (e) {
          if ((e as { status?: number } | null)?.status !== 404) throw e;
        }
      }
      if (item.serverAttachmentId && serverId) {
        const gone = item.serverAttachmentId;
        qc.setQueryData<CaptureDetail>(noteDetailKey(serverId), (d) =>
          d ? { ...d, attachments: d.attachments.filter((a) => a.id !== gone) } : d,
        );
        // A recording's transcript is part of what Learn reads: the server says if it changed.
        if (item.kind === "audio") void qc.invalidateQueries({ queryKey: noteDetailKey(serverId) });
      }
    } catch (e) {
      setActionError(e instanceof CaptureOutboxError ? plain(outboxErrorToMessage(e)) : describeCaptureError(e, "remove this"));
    }
  };

  const transcribe = async (attachmentId: string): Promise<void> => {
    if (!serverId) return;
    setActionError(null);
    setTranscribingId(attachmentId);
    try {
      await transcribeCapture(client, serverId, { attachment_id: attachmentId });
      deadlines.current.set(attachmentId, Date.now() + TRANSCRIBE_WINDOW_MS);
      await qc.invalidateQueries({ queryKey: noteDetailKey(serverId) });
      setTick((n) => n + 1);
    } catch (e) {
      setActionError(describeCaptureError(e, "transcribe this"));
    } finally {
      setTranscribingId(null);
    }
  };

  const downloadMemory = (m: MemoryItem): void => {
    const ext = m.mimeType.split("/")[1] ?? "bin";
    downloadBlob(m.blob, `${m.kind === "image" ? "photo" : "recording"}.${ext}`);
  };
  const discardMemory = (m: MemoryItem): void => updateMemory((l) => l.filter((x) => x.id !== m.id));

  // --- leaving, deleting, discarding ----------------------------------------------------
  const goBack = async (): Promise<void> => {
    if (barRef.current?.isRecording()) {
      const keep = await confirm({
        title: "Stop and keep the recording?",
        confirmLabel: "Keep",
        cancelLabel: "Discard",
        destructive: false,
      });
      await barRef.current.finish(keep);
    }
    if (!(await mayLoseMemory())) return;
    await engineRef.current?.close("back");
    if (hasAppHistory()) navigate(-1);
    else navigate("/capture");
  };

  const deleteNote = async (): Promise<void> => {
    const ok = await confirm({
      title: "Delete this note?",
      description:
        "It's removed from your notes and from chat, also for anyone you shared it with. Its photos and recordings are deleted too.",
      confirmLabel: "Delete",
    });
    if (!ok || !engineRef.current) return;
    setActionError(null);
    const r = await engineRef.current.deleteNote();
    if (r === "deleted") {
      notifyDone("Note deleted");
      navigate("/capture", { replace: true });
    } else {
      setActionError(plain(r.error));
    }
  };

  const discardLocal = async (): Promise<void> => {
    const ok = await confirm({
      title: "Discard changes on this device?",
      description: "Your unsent changes are removed. The note on your server stays as it is.",
      confirmLabel: "Discard",
    });
    if (!ok) return;
    engineRef.current?.dispose();
    try {
      await discardOutboxItem(init.localId, ownerId);
    } catch (e) {
      setActionError(plain(outboxErrorToMessage(e)));
      return;
    }
    navigate("/capture", { replace: true });
  };

  const saveAsNew = async (): Promise<void> => {
    // The editor is replaced by the new note's, as if it were left.
    if (!(await mayLoseMemory())) return;
    try {
      const id = await engineRef.current?.saveAsNew();
      if (id) cb.current.onForked(id);
    } catch (e) {
      setActionError(plain(outboxErrorToMessage(e)));
    }
  };

  const discardGone = async (): Promise<void> => {
    engineRef.current?.dispose();
    try {
      await discardOutboxItem(init.localId, ownerId);
    } catch {
      /* the row is gone already */
    }
    if (serverId) removeNoteFromCaches(qc, serverId);
    navigate("/capture", { replace: true });
  };

  // --- render ---------------------------------------------------------------------------
  const suspended = state?.status === "suspended";
  const inputsDisabled = suspended;
  const barDisabled = suspended || !engine;
  const goneState = !!state?.gone || row?.last_error_code === "gone" || row?.last_error_code === "conflict";
  const rejected = !!row?.attachments.some((a) => a.state === "rejected");
  const tags = detail?.tags ?? row?.tags ?? [];
  const hasServerCopy = !!serverId;
  const unsentEdit = !!row && row.origin === "edit" && !isRowClean(row);
  const recallState = detail?.recall_state ?? "current";
  const hasWords =
    fields.title.trim() !== "" ||
    fields.text.trim() !== "" ||
    !!detail?.transcripts?.some((t) => t.transcript_status === "complete" && !!t.transcript_text?.trim());
  // Learn reads what the server holds, so it waits until the screen is saved.
  const screenAhead =
    !engine || ["unsaved", "saving", "on_device", "error", "suspended"].includes(state?.status ?? "");

  return (
    <div data-testid="note-editor" className="flex flex-col">
      <div className="sticky top-0 z-10 -mx-1 flex items-center gap-1 bg-background px-1 py-2">
        <Button type="button" variant="ghost" size="icon" aria-label="Back" onClick={() => void goBack()}>
          <ArrowLeft aria-hidden="true" />
        </Button>
        <p
          role="status"
          aria-live="polite"
          data-testid="note-status"
          className="m-0 min-w-0 flex-1 truncate text-sm text-muted-foreground"
        >
          {statusLine(state, online, rejected)}
        </p>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={fields.pinned ? "Unpin" : "Pin"}
          aria-pressed={fields.pinned}
          disabled={inputsDisabled || !engine}
          onClick={() => setPinned(!fields.pinned)}
        >
          {fields.pinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
        </Button>
        <InfoTip about="notes" docs={pageDocs("capture")}>
          {help.capture.about}
        </InfoTip>
        <DropdownMenu>
          <DropdownMenuTrigger render={<Button type="button" variant="ghost" size="icon" aria-label="Note actions" />}>
            <span aria-hidden="true" className="text-lg leading-none">
              ⋮
            </span>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-auto min-w-56">
            {checklist ? (
              <DropdownMenuItem disabled={suspended} onClick={hideCheckboxes}>
                Hide checkboxes
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuItem
              variant="destructive"
              disabled={suspended || (hasServerCopy && !online)}
              onClick={() => void deleteNote()}
            >
              Delete note
              {hasServerCopy && !online ? (
                <span className="block text-xs font-normal text-muted-foreground">{CONNECTION_COPY}</span>
              ) : null}
            </DropdownMenuItem>
            {unsentEdit ? (
              <DropdownMenuItem disabled={suspended} onClick={() => void discardLocal()}>
                Discard changes on this device
              </DropdownMenuItem>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* The note itself, framed like its card on the grid; the controls follow the text. */}
      <div data-testid="note-frame" className={`${NOTE_SURFACE_CLASS} px-3 pt-1`}>
        <input
          type="text"
          aria-label="Title"
          placeholder="Title"
          maxLength={MAX_CAPTURE_TITLE}
          value={fields.title}
          disabled={inputsDisabled}
          onChange={(e) => apply({ title: e.target.value })}
          className="w-full border-0 bg-transparent px-1 py-2 text-xl font-semibold outline-none placeholder:text-muted-foreground"
        />
        {checklist ? (
          <ChecklistEditor
            text={fields.text}
            disabled={inputsDisabled}
            autoFocus={listAsked}
            onChange={(text) => apply({ text })}
          />
        ) : (
          <textarea
            ref={bodyRef}
            aria-label="Note"
            placeholder="Note"
            maxLength={MAX_CAPTURE_TEXT}
            value={fields.text}
            disabled={inputsDisabled}
            onChange={(e) => apply({ text: e.target.value })}
            className="min-h-24 w-full resize-none border-0 bg-transparent px-1 py-1 text-base shadow-none outline-none focus-visible:ring-0"
          />
        )}

        {fieldUrl || links.length > 0 || tags.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 py-2" data-testid="note-chips">
            {fieldUrl ? (
              <span className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-sm" data-testid="note-link-field">
                <a href={fieldUrl} target="_blank" rel="noopener noreferrer" className="underline">
                  {linkHost(fieldUrl)}
                </a>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label="Remove link"
                  disabled={inputsDisabled}
                  onClick={() => apply({ url: null })}
                >
                  ×
                </Button>
              </span>
            ) : null}
            {links
              .filter((l) => l !== fieldUrl)
              .map((l) => (
                <a
                  key={l}
                  href={l}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="note-link"
                  className="rounded-full border px-2 py-0.5 text-sm underline"
                >
                  {linkHost(l)}
                </a>
              ))}
            {tags.map((t) => (
              <Badge key={t} variant="secondary">
                {t}
              </Badge>
            ))}
          </div>
        ) : null}

        {serverId && detail?.links && detail.links.length > 0 ? (
          <NoteLinkPages captureId={serverId} links={detail.links} disabled={!online} />
        ) : null}

        <NoteAttachments
          client={client}
          localId={init.localId}
          ownerId={ownerId}
          serverId={serverId}
          rowAttachments={row?.attachments ?? []}
          detail={detail}
          memoryItems={memoryItems}
          awaitingTranscript={awaitingIds}
          uploading={state?.status === "saving"}
          online={online}
          disabled={suspended}
          transcribingId={transcribingId}
          onRemove={(item) => void removeItem(item)}
          onTranscribe={(id) => void transcribe(id)}
          onDownloadMemory={downloadMemory}
          onDiscardMemory={discardMemory}
        />

        {mediaError ? (
          <p role="alert" className="m-0 py-1 text-sm text-destructive" data-testid="note-media-error">
            {mediaError}
          </p>
        ) : null}
        <ErrorAlert error={actionError} className="my-2" />

        {goneState ? (
          <div className="my-2 flex flex-wrap gap-2" data-testid="note-gone">
            <Button type="button" onClick={() => void saveAsNew()}>
              Save as a new note
            </Button>
            <Button type="button" variant="outline" onClick={() => void discardGone()}>
              Discard
            </Button>
          </div>
        ) : null}

        <div className="mt-2 px-1">
          <NoteChatSwitch
            inChat={fields.in_chat}
            recallState={recallState}
            onChange={setInChat}
            disabled={inputsDisabled}
          />
          {!checklist && serverId && hasWords && !goneState ? (
            <NoteLearnControl
              key={serverId}
              captureId={serverId}
              status={detail?.learn_status ?? "never"}
              disabled={!online || screenAhead}
              onAsked={() => setLearnAsked(true)}
            />
          ) : null}
          <VoiceRecorderBar
            ref={barRef}
            onChecklist={showCheckboxes}
            checklistActive={checklist}
            onPhotos={onPhotos}
            onRecording={onRecording}
            onAudioFile={onAudioFile}
            onAbandoned={onAbandoned}
            disabled={barDisabled}
          />
        </div>
      </div>
      {dialog}
    </div>
  );
}

// --- a note opened while the server cannot be reached (S6) --------------------------------

export interface ReadOnlyNote {
  title: string;
  text: string;
  url: string | null;
  inChat: boolean;
  pinned: boolean;
  tags: string[];
  /** The attachments the server holds, when a detail is cached. */
  attachmentCount: number | null;
}

export function NoteReadOnly({
  note,
  notice,
  pendingNotice,
  onBack,
  onRetry,
}: {
  note: ReadOnlyNote;
  notice: string;
  /** "Your changes upload when you're back online." when an edit row waits. */
  pendingNotice?: string;
  onBack: () => void;
  onRetry?: () => void;
}): JSX.Element {
  const links = findLinks(note.text);
  const url = safeHttpUrl(note.url);
  return (
    <div data-testid="note-editor-readonly" className="flex flex-col">
      <div className="sticky top-0 z-10 flex items-center gap-1 bg-background py-2">
        <Button type="button" variant="ghost" size="icon" aria-label="Back" onClick={onBack}>
          <ArrowLeft aria-hidden="true" />
        </Button>
        <p role="status" className="m-0 flex-1 text-sm text-muted-foreground" data-testid="note-status">
          {notice}
        </p>
        {onRetry ? (
          <Button type="button" size="sm" variant="outline" onClick={onRetry}>
            Try again
          </Button>
        ) : null}
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={note.pinned ? "Unpin" : "Pin"}
          aria-pressed={note.pinned}
          disabled
        >
          {note.pinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
        </Button>
      </div>
      {pendingNotice ? (
        <p className="m-0 pb-2 text-sm text-muted-foreground" data-testid="note-pending-notice">
          {pendingNotice}
        </p>
      ) : null}
      <div data-testid="note-frame" className={`${NOTE_SURFACE_CLASS} px-3 pt-1`}>
        <input
          type="text"
          aria-label="Title"
          placeholder="Title"
          readOnly
          value={note.title}
          className="w-full border-0 bg-transparent px-1 py-2 text-xl font-semibold outline-none"
        />
        {isChecklistText(note.text) ? (
          <ChecklistEditor key={note.text} text={note.text} readOnly />
        ) : (
          <textarea
            aria-label="Note"
            placeholder="Note"
            readOnly
            value={note.text}
            className="min-h-24 w-full resize-none border-0 bg-transparent px-1 py-1 text-base shadow-none outline-none focus-visible:ring-0"
          />
        )}
        {url || links.length > 0 || note.tags.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 py-2">
            {[...(url ? [url] : []), ...links.filter((l) => l !== url)].map((l) => (
              <a key={l} href={l} target="_blank" rel="noopener noreferrer" className="rounded-full border px-2 py-0.5 text-sm underline">
                {linkHost(l)}
              </a>
            ))}
            {note.tags.map((t) => (
              <Badge key={t} variant="secondary">
                {t}
              </Badge>
            ))}
          </div>
        ) : null}
        {note.attachmentCount === null || note.attachmentCount > 0 ? (
          <p className="m-0 py-1 text-sm text-muted-foreground">Photos and recordings show when you&apos;re back online.</p>
        ) : null}
        <div className="mt-2 px-1">
          <NoteChatSwitch inChat={note.inChat} recallState="current" onChange={() => undefined} disabled />
          <VoiceRecorderBar
            onChecklist={() => undefined}
            checklistActive={isChecklistText(note.text)}
            onPhotos={() => undefined}
            onRecording={() => undefined}
            onAudioFile={() => undefined}
            disabled
            disabledReason={CONNECTION_COPY}
          />
        </div>
      </div>
    </div>
  );
}
