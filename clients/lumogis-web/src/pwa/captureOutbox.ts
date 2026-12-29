// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Phase 5F — local capture outbox (IndexedDB via idb-keyval), plus the v2 device-note store
// and upload protocol of LUM-977 step 2b (v1 rows are read only to move them to v2).
//
// v2: every unsent change to a note is kept here and uploaded while Lumogis is open (by the
// open editor, on sign-in, when the connection returns, when the app comes back to the front,
// after a change, and on a timer while notes wait); never from a service worker or Background
// Sync (LUM-977 step 2b). No Cache Storage.
//
// LUM-886 owner rule: every row carries `owner_user_id`. List, stats, sync, discard and
// the voice clip-count cap act only on the signed-in member's rows, and a sync stops as
// soon as the live session is no longer that member's. Rows survive sign-out — they can
// be the only copy of a capture — so the sign-out boundary module never touches the
// outbox. Rows written before this change have no owner and are never auto-synced.

import { createStore, del, get, getMany, keys as idbKeys, set, type UseStore } from "idb-keyval";

import type { ApiClient } from "../api/client";
import { ApiError, apiErrorFrom } from "../api/client";
import {
  deleteCaptureAttachment,
  formatCaptureErrorMessage,
  patchCapture,
  uploadCaptureAttachment,
} from "../api/captures";
import { describeError } from "../copy/errors";
import { safeHttpUrl } from "../util/safeHttpUrl";
import { randomUuid } from "../util/uuid";
import { shareKey, type SharedPhoto } from "./shareInbox";

/** Pending voice clips cap (plan §13). */
export const MAX_PENDING_VOICE_CLIPS = 10;

/** Align with server `CAPTURE_MAX_AUDIO_BYTES` — single clip cannot upload if larger. */
export const MAX_SINGLE_AUDIO_BYTES = 26_214_400;

const INDEX_KEY = "lumogis:capture-outbox:index";

function metaKey(localCaptureId: string): string {
  return `lumogis:capture-outbox:meta:${localCaptureId}`;
}

function blobKey(localAttachmentId: string): string {
  return `lumogis:capture-outbox:blob:${localAttachmentId}`;
}

export type CaptureOutboxStatus = "local_pending" | "syncing" | "synced" | "failed";

/** Persisted metadata (blobs stored under {@link blobKey}). */
export type CaptureOutboxItemMeta =
  | CaptureOutboxTextUrlMeta
  | CaptureOutboxAudioMeta;

export interface CaptureOutboxTextUrlMeta {
  local_capture_id: string;
  kind: "text" | "url";
  title?: string;
  text?: string;
  url?: string;
  tags?: string[];
  created_at: string;
  status: CaptureOutboxStatus;
  last_error: string | null;
  /** Absent = written before LUM-886; such rows are never auto-synced. */
  owner_user_id?: string;
}

export interface CaptureOutboxAudioMeta {
  local_capture_id: string;
  local_attachment_id: string;
  kind: "audio";
  title?: string;
  text?: string;
  url?: string;
  tags?: string[];
  mime_type: string;
  size_bytes: number;
  duration_seconds?: number;
  created_at: string;
  status: CaptureOutboxStatus;
  last_error: null | string;
  /** Absent = written before LUM-886; such rows are never auto-synced. */
  owner_user_id?: string;
}

export type CaptureOutboxBackend = {
  get: (key: string) => Promise<unknown>;
  set: (key: string, value: unknown) => Promise<void>;
  del: (key: string) => Promise<void>;
};

let backendOverride: CaptureOutboxBackend | null = null;

function backend(): CaptureOutboxBackend {
  if (backendOverride) return backendOverride;
  return {
    get: (key: string) => get(key) as Promise<unknown>,
    set: (key: string, value: unknown) => set(key, value),
    del: (key: string) => del(key),
  };
}

/** Swap storage (Vitest). Pass `null` to restore default idb-keyval. */
export function __setCaptureOutboxBackendForTests(b: CaptureOutboxBackend | null): void {
  backendOverride = b;
}

export class CaptureOutboxError extends Error {
  constructor(
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "CaptureOutboxError";
  }
}

async function readIndex(): Promise<string[]> {
  const v = await backend().get(INDEX_KEY);
  if (!Array.isArray(v)) return [];
  return v.filter((x): x is string => typeof x === "string");
}

async function writeIndex(ids: string[]): Promise<void> {
  await backend().set(INDEX_KEY, ids);
}

export async function removeFromIndex(id: string): Promise<void> {
  const idx = await readIndex();
  await writeIndex(idx.filter((x) => x !== id));
}

/**
 * Rows with no owner, written before LUM-886 (never synced automatically). Rows from the old
 * outbox are moved to v2 by `listDeviceNotes`, which keeps them ownerless, so this lists v2 rows.
 */
export async function listLegacyOutboxItems(): Promise<DeviceNote[]> {
  const rows = await readAllRows();
  return rows
    .filter((r) => typeof r.owner_user_id !== "string")
    .sort((x, y) => y.updated_at.localeCompare(x.updated_at));
}

async function saveMeta(m: CaptureOutboxItemMeta): Promise<void> {
  try {
    await backend().set(metaKey(m.local_capture_id), m);
  } catch {
    throw new CaptureOutboxError("idb_unavailable", "Could not save to local storage.");
  }
}

/** Remove a row and its blob with no owner check (callers have already checked). */
async function removeOutboxRow(localCaptureId: string): Promise<void> {
  const raw = await backend().get(metaKey(localCaptureId));
  const meta = raw as CaptureOutboxItemMeta | undefined;
  if (meta?.kind === "audio") {
    try {
      await backend().del(blobKey(meta.local_attachment_id));
    } catch {
      /* soft */
    }
  }
  try {
    await backend().del(metaKey(localCaptureId));
  } catch {
    /* soft */
  }
  await removeFromIndex(localCaptureId);
}

/**
 * Discard one row. Refuses another member's row (`not_owner`); the member's own rows
 * and legacy (ownerless) rows are discarded. A missing id is a no-op.
 */
export async function discardOutboxItem(localCaptureId: string, ownerUserId: string): Promise<void> {
  // A v2 row (LUM-977 step 2b) first: an `origin: "edit"` row goes without a server call (the
  // server note stays), any other row goes with its Blobs.
  if (await discardDeviceNoteRow(localCaptureId, ownerUserId)) return;
  const raw = (await backend().get(metaKey(localCaptureId))) as CaptureOutboxItemMeta | undefined;
  if (raw && typeof raw.owner_user_id === "string" && raw.owner_user_id !== ownerUserId) {
    throw new CaptureOutboxError("not_owner", "This capture belongs to someone else.");
  }
  await removeOutboxRow(localCaptureId);
}

/** Give a legacy row to `ownerUserId`. Returns false unless the row exists and has no owner. */
export async function claimLegacyOutboxItem(localCaptureId: string, ownerUserId: string): Promise<boolean> {
  const claimed = await claimDeviceNoteRow(localCaptureId, ownerUserId);
  if (claimed !== null) return claimed;
  const raw = (await backend().get(metaKey(localCaptureId))) as CaptureOutboxItemMeta | undefined;
  if (!raw || typeof raw !== "object" || typeof raw.owner_user_id === "string") return false;
  await saveMeta({ ...raw, owner_user_id: ownerUserId });
  return true;
}

function requireOwner(ownerUserId: string): string {
  const id = typeof ownerUserId === "string" ? ownerUserId.trim() : "";
  if (!id) {
    throw new CaptureOutboxError("no_owner", "Sign in again to save captures on this device.");
  }
  return id;
}

export function outboxErrorToMessage(err: unknown): string {
  if (err instanceof CaptureOutboxError) return err.message;
  if (err instanceof Error) return describeError(err).message;
  return "Something went wrong.";
}

// =====================================================================================
// LUM-977 step 2b — device notes (format v2) and the upload protocol
// =====================================================================================
//
// One row per note under `lumogis:capture-notes:`, any number of photos and recordings, kept
// until the server has acknowledged every word and file. Every unsent change of a note lives
// here (P0); `syncDeviceNotes` is the only code that sends note content. All row, index, Blob
// and `moved` writes go through `transact`, one IndexedDB readwrite transaction on idb-keyval's
// own database and store, so a row and its Blobs are written and removed together.

/** Single photo cap (the server's `CAPTURE_MAX_IMAGE_BYTES`). */
export const MAX_SINGLE_IMAGE_BYTES = 10 * 1024 * 1024;

/** Photos and recordings waiting on this device, all members together (pending only). */
export const MAX_LOCAL_MEDIA_BYTES_TOTAL = 100 * 1024 * 1024;

export const CAPTURE_NOTES_PREFIX = "lumogis:capture-notes:";
const V2_INDEX = `${CAPTURE_NOTES_PREFIX}index`;
const V2_BLOB_PREFIX = `${CAPTURE_NOTES_PREFIX}blob:`;
const COMPOSE_DRAFT_KEY = "lumogis:draft:capture:__quickcapture__";

function rowKey(localId: string): string {
  return `${CAPTURE_NOTES_PREFIX}meta:${localId}`;
}
function v2BlobKey(localAttachmentId: string): string {
  return `${V2_BLOB_PREFIX}${localAttachmentId}`;
}
function movedKey(localId: string): string {
  return `${CAPTURE_NOTES_PREFIX}moved:${localId}`;
}

export interface NoteFields {
  title: string;
  text: string;
  url: string | null;
  in_chat: boolean;
  pinned: boolean;
}

/** The one list of a note's fields: every loop over them reads this. */
export const NOTE_FIELD_KEYS = ["title", "text", "url", "in_chat", "pinned"] as const;

/** What an empty create holds on the server. */
export const EMPTY_FIELDS: NoteFields = { title: "", text: "", url: null, in_chat: true, pinned: false };

/** A write applies only the keys present (per-field, so two tabs keep each other's change). */
export type DeviceNotePatch = Partial<NoteFields> & { tags?: string[] };

export interface DeviceAttachment {
  local_attachment_id: string;
  kind: "image" | "audio";
  mime_type: string;
  size_bytes: number;
  created_at: string;
  blob_key: string | null;
  state: "pending" | "uploaded" | "rejected";
  server_attachment_id?: string;
  error?: string;
}

/** Passed with every engine write, so a missing row is (re)created as the right kind. */
export interface RowIdentity {
  origin: "new" | "edit";
  serverCaptureId?: string;
  base: NoteFields | null;
  sessionId: string;
}

export interface DeviceNote {
  v: 2;
  local_capture_id: string;
  origin: "new" | "edit";
  owner_user_id?: string;
  fields: NoteFields;
  tags?: string[];
  base: NoteFields | null;
  attachments: DeviceAttachment[];
  rev: number;
  acked_rev: number;
  created_at: string;
  updated_at: string;
  status: "idle" | "syncing";
  sync_lease?: { tab_id: string; until: number };
  next_attempt_at?: number;
  /** Consecutive 500 / 503 / timeout answers; sets the per-row backoff (30 s doubling to 15 min). */
  attempt_failures?: number;
  last_error: string | null;
  last_error_code?: "rejected" | "http" | "gone" | "conflict";
  server_capture_id?: string;
  from_v1?: true;
  created_in_session?: string;
  attachment_added_in_session?: string;
}

/** The upload protocol's lease on a row, in `SyncClock` milliseconds. */
export interface SyncClock {
  now(): number;
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

const realClock: SyncClock = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (h) => globalThis.clearTimeout(h as ReturnType<typeof setTimeout>),
};

/** Names this tab in row leases. */
export const TAB_ID = randomUuid();

const nowIso = (): string => new Date().toISOString();

export function cloneFields(f: NoteFields): NoteFields {
  return Object.fromEntries(NOTE_FIELD_KEYS.map((k) => [k, f[k]])) as unknown as NoteFields;
}

/** Clean = the server has everything in the row: nothing to send, the grid ignores it. */
export function isRowClean(row: DeviceNote): boolean {
  return row.acked_rev === row.rev && !row.attachments.some((a) => a.state === "pending" || a.state === "rejected");
}

const isDeviceNote = (v: unknown): v is DeviceNote =>
  !!v && typeof v === "object" && (v as { v?: unknown }).v === 2;

/**
 * The one reader of a stored row. Rows written before notes could be pinned have no `pinned`
 * key; it reads as `false`, so an old row neither shows nor sends a pin.
 */
function readDeviceNote(raw: unknown): DeviceNote | null {
  if (!isDeviceNote(raw)) return null;
  if (raw.fields) raw.fields.pinned ??= false;
  if (raw.base) raw.base.pinned ??= false;
  return raw;
}

// --- Blob records are bytes (a Blob does not survive fake-indexeddb under jsdom) --------

export interface StoredBlob {
  v: 2;
  buffer: ArrayBuffer;
  type: string;
}

/** Read a Blob's bytes before a transaction opens (`arrayBuffer()` or, in jsdom 25, `FileReader`). */
export async function blobToStored(blob: Blob): Promise<StoredBlob> {
  let buffer: ArrayBuffer;
  const withBuffer = blob as Blob & { arrayBuffer?: () => Promise<ArrayBuffer> };
  if (typeof withBuffer.arrayBuffer === "function") {
    buffer = await withBuffer.arrayBuffer();
  } else {
    buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result as ArrayBuffer);
      reader.onerror = () => reject(reader.error ?? new Error("read failed"));
      reader.readAsArrayBuffer(blob);
    });
  }
  return { v: 2, buffer, type: blob.type };
}

/** A stored Blob record `{buffer, type}` (v2), or a real `Blob` (a v1 blob key from the old Web). */
export function readStoredBlob(value: unknown): Blob | null {
  if (typeof Blob !== "undefined" && value instanceof Blob) return value;
  if (value && typeof value === "object") {
    const rec = value as { buffer?: unknown; type?: unknown };
    if (Object.prototype.toString.call(rec.buffer) === "[object ArrayBuffer]") {
      return new Blob([rec.buffer as ArrayBuffer], { type: typeof rec.type === "string" ? rec.type : "" });
    }
  }
  return null;
}

// --- change events (this tab, and other tabs over BroadcastChannel) ---------------------

export interface DeviceNotesChange {
  /** The row that changed, or `null` when unknown. */
  localId: string | null;
  /** True when this tab made the change; false for a BroadcastChannel message from another tab. */
  local: boolean;
}

const changeListeners = new Set<(e: DeviceNotesChange) => void>();
let channel: BroadcastChannel | null | undefined;

function getChannel(): BroadcastChannel | null {
  if (channel !== undefined) return channel;
  if (typeof BroadcastChannel === "undefined") {
    channel = null;
    return channel;
  }
  try {
    const ch = new BroadcastChannel("lumogis-capture-notes");
    ch.onmessage = (ev: MessageEvent) => {
      const data = ev.data as { tab?: string; localId?: string | null } | null;
      if (data?.tab === TAB_ID) return;
      fanOut({ localId: data?.localId ?? null, local: false });
    };
    channel = ch;
  } catch {
    channel = null;
  }
  return channel;
}

function fanOut(e: DeviceNotesChange): void {
  for (const l of Array.from(changeListeners)) {
    try {
      l(e);
    } catch {
      /* a listener must not break a write */
    }
  }
}

function emitChange(localId: string | null): void {
  fanOut({ localId, local: true });
  try {
    getChannel()?.postMessage({ tab: TAB_ID, localId });
  } catch {
    /* channel closed */
  }
}

/** Every write of the store emits; so does a message from another tab (`local: false`). */
export function onDeviceNotesChanged(listener: (e: DeviceNotesChange) => void): () => void {
  getChannel();
  changeListeners.add(listener);
  return () => {
    changeListeners.delete(listener);
  };
}

// --- per-tab registries and module state -------------------------------------------------

const openRows = new Map<string, number>();

/** An open note engine owns its row in this tab: automatic runs and the 1-hour purge skip it. */
export function registerOpenRow(localId: string): () => void {
  openRows.set(localId, (openRows.get(localId) ?? 0) + 1);
  let released = false;
  return () => {
    if (released) return;
    released = true;
    const n = (openRows.get(localId) ?? 1) - 1;
    if (n <= 0) openRows.delete(localId);
    else openRows.set(localId, n);
  };
}

export function isRowOpenInThisTab(localId: string): boolean {
  return (openRows.get(localId) ?? 0) > 0;
}

let sendsInFlight = new Map<string, Promise<RowOutcome>>();
let persistAsked = false;
const resetListeners = new Set<() => void>();

/** Other module-level state (the auto-sync hook's) registers its own reset here. */
export function onCaptureNotesModuleReset(fn: () => void): () => void {
  resetListeners.add(fn);
  return () => {
    resetListeners.delete(fn);
  };
}

/**
 * Sign-out and member-switch step: this tab forgets sends in flight and the auto-sync
 * single-flight and backoff. Rows stay (they can be the only copy). Never throws.
 */
export function resetCaptureNotesModuleState(): void {
  sendsInFlight = new Map();
  for (const fn of Array.from(resetListeners)) {
    try {
      fn();
    } catch {
      /* ignore */
    }
  }
}

/** Resolves when no send of this row runs in this tab. */
export async function awaitRowIdle(localId: string): Promise<void> {
  const p = sendsInFlight.get(localId);
  if (p) await p.then(() => undefined, () => undefined);
}

function requestPersistOnce(): void {
  if (persistAsked) return;
  persistAsked = true;
  try {
    const storage = (globalThis.navigator as Navigator | undefined)?.storage;
    void storage?.persist?.();
  } catch {
    /* result ignored */
  }
}

/** Vitest only: fresh module-level state (leases, persist flag, registry, listeners). */
export function __resetCaptureNotesForTests(): void {
  sendsInFlight = new Map();
  persistAsked = false;
  openRows.forEach((_v, k) => openRows.delete(k));
  changeListeners.forEach((l) => changeListeners.delete(l));
  try {
    channel?.close();
  } catch {
    /* ignored */
  }
  channel = undefined;
  faultHook = null;
}

// --- transact -------------------------------------------------------------------------

let notesStore: UseStore | null = null;
function defaultStore(): UseStore {
  // The same database and store `get` / `set` / `del` use: one place for every key.
  if (!notesStore) notesStore = createStore("keyval-store", "keyval");
  return notesStore;
}

export interface TxWriter {
  put(key: string, value: unknown): void;
  del(key: string): void;
}

let faultHook: ((label: string) => void) | null = null;
/** Vitest only: a hook run inside every `transact` after its writes; throwing aborts it. */
export function __setCaptureNotesFaultForTests(fn: ((label: string) => void) | null): void {
  faultHook = fn;
}

class RetryTransaction extends Error {}

/**
 * One readwrite transaction: reads `keysToRead`, lets `fn` put, delete or leave each one (or
 * throw to abort, which rolls every write back), and resolves after the transaction commits.
 * `fn` is synchronous over the values read: an IndexedDB transaction commits as soon as it
 * waits on anything but its own requests, so slow work (reading a Blob) happens before.
 */
function transact<R>(
  label: string,
  keysToRead: string[],
  fn: (vals: ReadonlyMap<string, unknown>, w: TxWriter) => R,
): Promise<R> {
  const wanted = Array.from(new Set(keysToRead));
  return defaultStore()("readwrite", (store) =>
    new Promise<R>((resolve, reject) => {
      const tx = store.transaction;
      const vals = new Map<string, unknown>();
      let result: R;
      let thrown: unknown;
      let hasThrown = false;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(hasThrown ? thrown : (tx.error ?? new Error("transaction aborted")));
      tx.onerror = () => {
        /* the abort handler reports it */
      };
      const w: TxWriter = {
        put: (k, v) => {
          store.put(v, k);
        },
        del: (k) => {
          store.delete(k);
        },
      };
      const run = (): void => {
        try {
          result = fn(vals, w);
          faultHook?.(label);
        } catch (e) {
          hasThrown = true;
          thrown = e;
          try {
            tx.abort();
          } catch {
            reject(e);
          }
        }
      };
      if (wanted.length === 0) {
        run();
        return;
      }
      let left = wanted.length;
      for (const k of wanted) {
        const req = store.get(k);
        req.onsuccess = () => {
          vals.set(k, req.result);
          left -= 1;
          if (left === 0) run();
        };
      }
    }),
  );
}

async function writeTx<R>(
  label: string,
  keysToRead: string[],
  fn: (vals: ReadonlyMap<string, unknown>, w: TxWriter) => R,
): Promise<R> {
  try {
    return await transact(label, keysToRead, fn);
  } catch (e) {
    if (e instanceof CaptureOutboxError || e instanceof RetryTransaction) throw e;
    throw new CaptureOutboxError("idb_unavailable", "Could not save to local storage.");
  }
}

async function readRow(localId: string): Promise<DeviceNote | null> {
  try {
    const v = await get(rowKey(localId));
    return readDeviceNote(v);
  } catch {
    return null;
  }
}

async function readIndexV2(): Promise<string[]> {
  try {
    const v = await get(V2_INDEX);
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

async function readAllRows(): Promise<DeviceNote[]> {
  const ids = await readIndexV2();
  if (ids.length === 0) return [];
  try {
    const vals = await getMany(ids.map(rowKey));
    return vals.map(readDeviceNote).filter((r): r is DeviceNote => r !== null);
  } catch {
    return [];
  }
}

function blobKeysOf(row: DeviceNote): string[] {
  return row.attachments.map((a) => a.blob_key).filter((k): k is string => typeof k === "string");
}

function addToIndex(vals: ReadonlyMap<string, unknown>, w: TxWriter, localId: string): void {
  const idx = Array.isArray(vals.get(V2_INDEX)) ? [...(vals.get(V2_INDEX) as string[])] : [];
  if (!idx.includes(localId)) {
    idx.push(localId);
    w.put(V2_INDEX, idx);
  }
}

function removeFromIndexTx(vals: ReadonlyMap<string, unknown>, w: TxWriter, localId: string): void {
  const idx = Array.isArray(vals.get(V2_INDEX)) ? (vals.get(V2_INDEX) as string[]) : [];
  if (idx.includes(localId)) w.put(V2_INDEX, idx.filter((x) => x !== localId));
}

/**
 * A transaction on one row and the Blobs it names. The Blob keys are read first; the
 * transaction re-checks them and retries when the row grew another Blob meanwhile.
 */
async function rowTx<R>(
  label: string,
  localId: string,
  extraKeys: string[],
  fn: (row: DeviceNote | undefined, vals: ReadonlyMap<string, unknown>, w: TxWriter) => R,
): Promise<R> {
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const pre = await readRow(localId);
    const blobKeys = pre ? blobKeysOf(pre) : [];
    try {
      return await writeTx(label, [rowKey(localId), V2_INDEX, ...extraKeys, ...blobKeys], (vals, w) => {
        const raw = vals.get(rowKey(localId));
        const row = readDeviceNote(raw) ?? undefined;
        if (row && blobKeysOf(row).some((k) => !blobKeys.includes(k))) throw new RetryTransaction();
        return fn(row, vals, w);
      });
    } catch (e) {
      if (e instanceof RetryTransaction) continue;
      throw e;
    }
  }
  throw new CaptureOutboxError("idb_unavailable", "Could not save to local storage.");
}

function newRowFor(localId: string, owner: string, create: RowIdentity): DeviceNote {
  const t = nowIso();
  const row: DeviceNote = {
    v: 2,
    local_capture_id: localId,
    origin: create.origin,
    owner_user_id: owner,
    fields: cloneFields(create.base ?? EMPTY_FIELDS),
    base: create.base ? cloneFields(create.base) : null,
    attachments: [],
    rev: 0,
    acked_rev: 0,
    created_at: t,
    updated_at: t,
    status: "idle",
    last_error: null,
  };
  if (create.serverCaptureId) row.server_capture_id = create.serverCaptureId;
  if (create.origin === "new") row.created_in_session = create.sessionId;
  return row;
}

/** A content write: moves `rev` and `updated_at`, and clears the retry state. */
function touchContent(row: DeviceNote): void {
  row.rev += 1;
  row.updated_at = nowIso();
  row.last_error = null;
  delete row.last_error_code;
  delete row.next_attempt_at;
  delete row.attempt_failures;
}

function requireOwnerId(ownerUserId: string): string {
  return requireOwner(ownerUserId);
}

function normalizeMime(mime: string): string {
  return mime.split(";")[0]!.trim().toLowerCase();
}

// --- the device-note API -----------------------------------------------------------------

/**
 * Write the keys present in `patch` into the row, creating it when missing (as `create` says).
 * `rev` and `updated_at` move only when a value changes, so an equal write is a no-op.
 * `"not_owner"` when the row belongs to someone else (or to nobody).
 */
export async function putDeviceNote(
  localId: string,
  ownerUserId: string,
  patch: DeviceNotePatch,
  create: RowIdentity,
): Promise<"ok" | "not_owner"> {
  const owner = requireOwnerId(ownerUserId);
  const out = await writeTx("put", [rowKey(localId), V2_INDEX], (vals, w) => {
    const raw = vals.get(rowKey(localId));
    let row = readDeviceNote(raw) ?? undefined;
    let created = false;
    if (!row) {
      row = newRowFor(localId, owner, create);
      created = true;
    } else if (row.owner_user_id !== owner) {
      return { result: "not_owner" as const, wrote: false, persist: false };
    }
    let changed = created;
    for (const k of NOTE_FIELD_KEYS) {
      if (!(k in patch)) continue;
      const next = patch[k] as never;
      if (row.fields[k] !== next) {
        (row.fields as unknown as Record<string, unknown>)[k] = next;
        changed = true;
      }
    }
    if (patch.tags && JSON.stringify(row.tags ?? []) !== JSON.stringify(patch.tags)) {
      row.tags = patch.tags.length ? [...patch.tags] : undefined;
      changed = true;
    }
    if (!changed) return { result: "ok" as const, wrote: false, persist: false };
    touchContent(row);
    w.put(rowKey(localId), row);
    addToIndex(vals, w, localId);
    return { result: "ok" as const, wrote: true, persist: created && !row.server_capture_id };
  });
  if (out.wrote) emitChange(localId);
  if (out.persist) requestPersistOnce();
  return out.result;
}

/** Store a photo or recording in the row (created when missing): Blob and row in one transaction. */
export async function addDeviceAttachment(
  localId: string,
  ownerUserId: string,
  file: Blob,
  kind: "image" | "audio",
  mimeType: string,
  create: RowIdentity,
): Promise<DeviceAttachment> {
  const owner = requireOwnerId(ownerUserId);
  const mime = normalizeMime(mimeType || file.type);
  const size = file.size;
  if (size <= 0) {
    throw new CaptureOutboxError("validation", kind === "audio" ? "Audio recording is empty." : "This photo is empty.");
  }
  if (kind === "image" && size > MAX_SINGLE_IMAGE_BYTES) {
    throw new CaptureOutboxError("image_too_large", "This photo is too large (max 10 MB).");
  }
  if (kind === "audio" && size > MAX_SINGLE_AUDIO_BYTES) {
    throw new CaptureOutboxError(
      "voice_payload_too_large",
      `This clip is too large (${(size / 1024 / 1024).toFixed(1)} MiB). The server limit is ${(MAX_SINGLE_AUDIO_BYTES / 1024 / 1024).toFixed(0)} MiB per file.`,
    );
  }

  const rows = await readAllRows();
  const kept = (a: DeviceAttachment): boolean => a.blob_key !== null && a.state !== "uploaded";
  if (kind === "audio") {
    const mine = rows
      .filter((r) => r.owner_user_id === owner)
      .reduce((n, r) => n + r.attachments.filter((a) => a.kind === "audio" && kept(a)).length, 0);
    if (mine >= MAX_PENDING_VOICE_CLIPS) {
      throw new CaptureOutboxError(
        "too_many_voice_clips",
        `You already have ${MAX_PENDING_VOICE_CLIPS} recordings waiting to upload. Let them upload, or remove some, before adding more.`,
      );
    }
  }
  const total = rows.reduce((n, r) => n + r.attachments.filter(kept).reduce((m, a) => m + a.size_bytes, 0), 0);
  if (total + size > MAX_LOCAL_MEDIA_BYTES_TOTAL) {
    throw new CaptureOutboxError(
      "media_total_quota",
      "Photo and recording storage on this device is full (100 MiB). Let waiting notes upload, or remove some photos or recordings. This includes notes from other people who use this device.",
    );
  }

  let stored: StoredBlob;
  try {
    stored = await blobToStored(file);
  } catch {
    throw new CaptureOutboxError("idb_unavailable", "Could not read this file.");
  }

  const aid = randomUuid();
  const attachment: DeviceAttachment = {
    local_attachment_id: aid,
    kind,
    mime_type: mime,
    size_bytes: size,
    created_at: nowIso(),
    blob_key: v2BlobKey(aid),
    state: "pending",
  };
  const out = await writeTx("add-attachment", [rowKey(localId), V2_INDEX, v2BlobKey(aid)], (vals, w) => {
    const raw = vals.get(rowKey(localId));
    let row = readDeviceNote(raw) ?? undefined;
    let created = false;
    if (!row) {
      row = newRowFor(localId, owner, create);
      created = true;
    } else if (row.owner_user_id !== owner) {
      throw new CaptureOutboxError("not_owner", "This note belongs to someone else.");
    }
    row.attachments.push(attachment);
    row.attachment_added_in_session = create.sessionId;
    touchContent(row);
    w.put(v2BlobKey(aid), stored);
    w.put(rowKey(localId), row);
    addToIndex(vals, w, localId);
    return { persist: created && !row.server_capture_id };
  });
  emitChange(localId);
  if (out.persist) requestPersistOnce();
  return attachment;
}

/**
 * A share kept by the service worker becomes a new note under the same id (LUM-978): the row, its
 * photos and the removal of the share are one transaction, so a share is never lost or doubled.
 * An empty share is only removed. `noRoom` counts photos left out because this device's photo
 * storage is full; when nothing else is left to save, the share stays where it is. `taken` is false
 * then, and when another tab was first.
 */
export async function importSharedNote(
  id: string,
  ownerUserId: string,
  words: { title: string; text: string } | null,
  photos: SharedPhoto[],
): Promise<{ taken: boolean; noRoom: number }> {
  const used = (await readAllRows())
    .flatMap((r) => r.attachments)
    .filter((a) => a.blob_key !== null && a.state !== "uploaded")
    .reduce((n, a) => n + a.size_bytes, 0);
  let room = MAX_LOCAL_MEDIA_BYTES_TOTAL - used;
  const kept = photos.filter((p) => {
    if (p.buffer.byteLength > room) return false;
    room -= p.buffer.byteLength;
    return true;
  });
  const noRoom = photos.length - kept.length;
  if (!words && kept.length === 0 && noRoom > 0) return { taken: false, noRoom };

  const taken = await writeTx("import-share", [shareKey(id), rowKey(id), V2_INDEX], (vals, w) => {
    if (vals.get(shareKey(id)) === undefined) return false;
    w.del(shareKey(id));
    if (vals.get(rowKey(id)) !== undefined || (!words && kept.length === 0)) return true;
    const row = newRowFor(id, ownerUserId, { origin: "new", base: null, sessionId: "share" });
    if (words) Object.assign(row.fields, words);
    for (const p of kept) {
      const aid = randomUuid();
      const stored: StoredBlob = { v: 2, buffer: p.buffer, type: p.type };
      w.put(v2BlobKey(aid), stored);
      row.attachments.push({
        local_attachment_id: aid,
        kind: "image",
        mime_type: p.type,
        size_bytes: p.buffer.byteLength,
        created_at: row.created_at,
        blob_key: v2BlobKey(aid),
        state: "pending",
      });
    }
    touchContent(row);
    w.put(rowKey(id), row);
    addToIndex(vals, w, id);
    return true;
  });
  if (taken) {
    emitChange(id);
    requestPersistOnce();
  }
  return { taken, noRoom };
}

/**
 * Remove a photo or recording that has not been uploaded. `"uploaded"`: it is on the server
 * (the caller deletes it there, then `markAttachmentRemoved`); `"missing"`: no such item.
 */
export async function removePendingAttachment(
  localId: string,
  ownerUserId: string,
  localAttachmentId: string,
): Promise<"removed" | "uploaded" | "missing"> {
  const owner = requireOwnerId(ownerUserId);
  const out = await rowTx("remove-pending", localId, [], (row, _vals, w) => {
    if (!row || row.owner_user_id !== owner) return "missing" as const;
    const item = row.attachments.find((a) => a.local_attachment_id === localAttachmentId);
    if (!item) return "missing" as const;
    if (item.state === "uploaded") return "uploaded" as const;
    row.attachments = row.attachments.filter((a) => a !== item);
    if (item.blob_key) w.del(item.blob_key);
    touchContent(row);
    w.put(rowKey(localId), row);
    return "removed" as const;
  });
  if (out === "removed") emitChange(localId);
  return out;
}

/** After a server delete: drop the item from the row without moving `rev` (a clean row stays clean). */
export async function markAttachmentRemoved(
  localId: string,
  ownerUserId: string,
  localAttachmentId: string,
): Promise<void> {
  const owner = requireOwnerId(ownerUserId);
  const wrote = await rowTx("mark-removed", localId, [], (row, _vals, w) => {
    if (!row || row.owner_user_id !== owner) return false;
    const item = row.attachments.find((a) => a.local_attachment_id === localAttachmentId);
    if (!item) return false;
    row.attachments = row.attachments.filter((a) => a !== item);
    if (item.blob_key) w.del(item.blob_key);
    w.put(rowKey(localId), row);
    return true;
  });
  if (wrote) emitChange(localId);
}

/** This member's row, or `null` (missing, or someone else's). */
export async function getDeviceNote(localId: string, ownerUserId: string): Promise<DeviceNote | null> {
  const row = await readRow(localId);
  return row && row.owner_user_id === ownerUserId ? row : null;
}

/** A pending row over a clean one, then the newest `updated_at`. */
function pickWinner(rows: DeviceNote[]): DeviceNote | null {
  if (rows.length === 0) return null;
  return [...rows].sort((a, b) => {
    const pa = isRowClean(a) ? 1 : 0;
    const pb = isRowClean(b) ? 1 : 0;
    if (pa !== pb) return pa - pb;
    return b.updated_at.localeCompare(a.updated_at);
  })[0]!;
}

/** The member's row for a server note (a new note's row once it has that id, or an edit row). */
export async function findRowForServerId(serverCaptureId: string, ownerUserId: string): Promise<DeviceNote | null> {
  const rows = await readAllRows();
  return pickWinner(
    rows.filter((r) => r.owner_user_id === ownerUserId && r.server_capture_id === serverCaptureId),
  );
}

/** The server id a device route moved to: from `edit-<id>`, or from a `moved` record. */
export async function getMovedServerId(localId: string): Promise<string | null> {
  if (localId.startsWith("edit-")) return localId.slice("edit-".length) || null;
  try {
    const v = (await get(movedKey(localId))) as { server_capture_id?: unknown } | undefined;
    return typeof v?.server_capture_id === "string" ? v.server_capture_id : null;
  } catch {
    return null;
  }
}

/** One of this member's Blobs (owner-checked through the row), rebuilt from its stored bytes. */
export async function getDeviceAttachmentBlob(
  localId: string,
  ownerUserId: string,
  localAttachmentId: string,
): Promise<Blob | null> {
  const row = await getDeviceNote(localId, ownerUserId);
  const item = row?.attachments.find((a) => a.local_attachment_id === localAttachmentId);
  if (!item?.blob_key) return null;
  try {
    return readStoredBlob(await get(item.blob_key));
  } catch {
    return null;
  }
}

function deleteRowTx(
  row: DeviceNote,
  vals: ReadonlyMap<string, unknown>,
  w: TxWriter,
  opts: { leaveMoved: boolean },
): void {
  w.del(rowKey(row.local_capture_id));
  for (const k of blobKeysOf(row)) w.del(k);
  removeFromIndexTx(vals, w, row.local_capture_id);
  if (opts.leaveMoved && row.origin === "new" && row.server_capture_id) {
    w.put(movedKey(row.local_capture_id), { server_capture_id: row.server_capture_id, at: nowIso() });
  }
}

/** Delete the row if it is still clean (one transaction). Leaves a `moved` record for a new note. */
export async function removeIfClean(localId: string, ownerUserId: string): Promise<boolean> {
  const owner = requireOwnerId(ownerUserId);
  const done = await rowTx("remove-if-clean", localId, [movedKey(localId)], (row, vals, w) => {
    if (!row || row.owner_user_id !== owner || !isRowClean(row)) return false;
    deleteRowTx(row, vals, w, { leaveMoved: true });
    return true;
  });
  if (done) emitChange(localId);
  return done;
}

/** Remove the row and every Blob it names (no owner prompt: callers have checked). */
export async function removeDeviceNote(localId: string, ownerUserId: string): Promise<void> {
  const owner = requireOwnerId(ownerUserId);
  const done = await rowTx("remove-note", localId, [], (row, vals, w) => {
    if (!row || row.owner_user_id !== owner) return false;
    deleteRowTx(row, vals, w, { leaveMoved: false });
    return true;
  });
  if (done) emitChange(localId);
}

/** Delete every row of one server note (the note was deleted) and its `moved` records. */
export async function removeRowsForServerId(serverCaptureId: string, ownerUserId: string): Promise<void> {
  const rows = (await readAllRows()).filter(
    (r) => r.owner_user_id === ownerUserId && r.server_capture_id === serverCaptureId,
  );
  for (const r of rows) await removeDeviceNote(r.local_capture_id, ownerUserId);
  try {
    const all = await idbKeys();
    for (const k of all) {
      if (typeof k !== "string" || !k.startsWith(`${CAPTURE_NOTES_PREFIX}moved:`)) continue;
      const v = (await get(k)) as { server_capture_id?: string } | undefined;
      if (v?.server_capture_id === serverCaptureId) await del(k);
    }
  } catch {
    /* moved records are ids only; a stale one only redirects to a note that answers 404 */
  }
}

/**
 * "Save as a new note": words and the photos and recordings not yet uploaded (pending or
 * rejected) move to a new `origin: "new"` row with `base: null`; the old row is removed.
 */
export async function forkAsNewNote(localId: string, ownerUserId: string): Promise<string> {
  const owner = requireOwnerId(ownerUserId);
  const newId = randomUuid();
  const ok = await rowTx("fork", localId, [rowKey(newId)], (row, vals, w) => {
    if (!row || row.owner_user_id !== owner) return false;
    const t = nowIso();
    const moved = row.attachments.filter((a) => a.state !== "uploaded");
    const fresh: DeviceNote = {
      v: 2,
      local_capture_id: newId,
      origin: "new",
      owner_user_id: owner,
      fields: cloneFields(row.fields),
      base: null,
      attachments: moved.map((a) => ({ ...a })),
      rev: 1,
      acked_rev: 0,
      created_at: t,
      updated_at: t,
      status: "idle",
      last_error: null,
    };
    if (row.tags?.length) fresh.tags = [...row.tags];
    if (moved.length) fresh.attachment_added_in_session = row.attachment_added_in_session ?? "fork";
    w.put(rowKey(newId), fresh);
    addToIndex(vals, w, newId);
    // The old row goes; the Blobs of moved items now belong to the new row.
    w.del(rowKey(localId));
    removeFromIndexTx(vals, w, localId);
    for (const a of row.attachments) if (a.state === "uploaded" && a.blob_key) w.del(a.blob_key);
    return true;
  });
  if (!ok) throw new CaptureOutboxError("missing", "This note is no longer on this device.");
  emitChange(newId);
  emitChange(localId);
  return newId;
}

/**
 * Sign-out and member-switch step: every clean row of every member is removed (a new note's
 * `moved` record keeps its id); a row pending only for a rejected item has its words blanked,
 * so no text the server already has stays on the device. Rows with unsent content stay.
 */
/**
 * The sign-out rule for one row (P12): a clean row goes; a row the server has every word of,
 * pending only for a rejected photo or recording, keeps the item but loses its text.
 */
function purgeSyncedRowTx(row: DeviceNote, vals: ReadonlyMap<string, unknown>, w: TxWriter): void {
  if (isRowClean(row)) {
    deleteRowTx(row, vals, w, { leaveMoved: true });
  } else if (
    row.acked_rev === row.rev &&
    !row.attachments.some((a) => a.state === "pending") &&
    row.attachments.some((a) => a.state === "rejected")
  ) {
    row.fields = cloneFields(EMPTY_FIELDS);
    row.base = cloneFields(EMPTY_FIELDS);
    delete row.tags;
    w.put(rowKey(row.local_capture_id), row);
  }
}

/** `purgeSyncedRowTx` for one row, used when an upload finishes after its member signed out. */
async function purgeSyncedRow(localId: string): Promise<void> {
  await rowTx("purge-clean", localId, [movedKey(localId)], (row, vals, w) => {
    if (row) purgeSyncedRowTx(row, vals, w);
  });
  emitChange(localId);
}

export async function purgeCleanRows(): Promise<boolean> {
  const rows = await readAllRows();
  let ok = true;
  for (const r of rows) {
    try {
      await rowTx("purge-clean", r.local_capture_id, [movedKey(r.local_capture_id)], (row, vals, w) => {
        if (row) purgeSyncedRowTx(row, vals, w);
      });
    } catch {
      ok = false;
    }
  }
  if (rows.length > 0) emitChange(null);
  return ok;
}

/** `discardOutboxItem` for a v2 row. Returns false when there is no v2 row under this id. */
async function discardDeviceNoteRow(localId: string, ownerUserId: string): Promise<boolean> {
  const row = await readRow(localId);
  if (!row) return false;
  if (typeof row.owner_user_id === "string" && row.owner_user_id !== ownerUserId) {
    throw new CaptureOutboxError("not_owner", "This capture belongs to someone else.");
  }
  await rowTx("discard", localId, [], (cur, vals, w) => {
    if (!cur) return;
    deleteRowTx(cur, vals, w, { leaveMoved: false });
  });
  emitChange(localId);
  return true;
}

/** `claimLegacyOutboxItem` for a v2 row: `true`/`false` when a v2 row exists, `null` when none. */
async function claimDeviceNoteRow(localId: string, ownerUserId: string): Promise<boolean | null> {
  const row = await readRow(localId);
  if (!row) return null;
  if (typeof row.owner_user_id === "string") return false;
  const owner = requireOwnerId(ownerUserId);
  const done = await rowTx("claim", localId, [], (cur, _vals, w) => {
    if (!cur || typeof cur.owner_user_id === "string") return false;
    cur.owner_user_id = owner;
    w.put(rowKey(localId), cur);
    return true;
  });
  if (done) emitChange(localId);
  return done;
}

// --- v1 rows and the compose draft move into v2 --------------------------------------------

function parseTagsRaw(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

function fieldsFromV1(title: string, text: string, url: string): NoteFields {
  let body = text;
  let link: string | null = null;
  const u = url.trim();
  if (u) {
    if (safeHttpUrl(u)) link = u;
    else body = body ? `${body}\n${u}` : u; // an unchecked "example.com" would 422 the whole PATCH
  }
  return { title, text: body, url: link, in_chat: true, pinned: false };
}

function convertV1(meta: CaptureOutboxItemMeta): DeviceNote {
  const t = meta.created_at;
  const row: DeviceNote = {
    v: 2,
    local_capture_id: meta.local_capture_id,
    origin: "new",
    fields: fieldsFromV1(meta.title ?? "", meta.text ?? "", meta.url ?? ""),
    base: null,
    attachments: [],
    rev: 1,
    acked_rev: 0,
    created_at: t,
    updated_at: t,
    status: "idle",
    last_error: null,
    from_v1: true,
  };
  if (typeof meta.owner_user_id === "string") row.owner_user_id = meta.owner_user_id;
  if (meta.tags?.length) row.tags = [...meta.tags];
  if (meta.kind === "audio") {
    row.attachments.push({
      local_attachment_id: meta.local_attachment_id,
      kind: "audio",
      mime_type: normalizeMime(meta.mime_type),
      size_bytes: meta.size_bytes,
      created_at: meta.created_at,
      blob_key: blobKey(meta.local_attachment_id),
      state: "pending",
    });
  }
  return row;
}

/**
 * Move v1 rows (`lumogis:capture-outbox:*`) and today's compose draft into v2 rows, once. A v1
 * row that fails to convert stays where it is (ids only in the warning).
 */
export async function migrateV1Rows(ownerUserId: string): Promise<void> {
  let ids: string[];
  try {
    const idx = await get(INDEX_KEY);
    ids = Array.isArray(idx) ? idx.filter((x): x is string => typeof x === "string") : [];
  } catch {
    ids = [];
  }
  for (const id of ids) {
    try {
      const raw = await get(metaKey(id));
      if (!raw || typeof raw !== "object") continue;
      const row = convertV1(raw as CaptureOutboxItemMeta);
      await writeTx("migrate-v1", [metaKey(id), INDEX_KEY, rowKey(id), V2_INDEX], (vals, w) => {
        if (!readDeviceNote(vals.get(rowKey(id)))) {
          w.put(rowKey(id), row);
          addToIndex(vals, w, id);
        }
        w.del(metaKey(id));
        const v1Idx = Array.isArray(vals.get(INDEX_KEY)) ? (vals.get(INDEX_KEY) as string[]) : [];
        w.put(INDEX_KEY, v1Idx.filter((x) => x !== id));
      });
      emitChange(id);
    } catch {
      console.warn("lumogis: capture row could not be converted", id);
    }
  }

  // The compose draft: drafts are wiped at every sign-out, so one present is this member's.
  try {
    const draft = await get(COMPOSE_DRAFT_KEY);
    if (draft === undefined) return;
    type Draft = { title?: unknown; text?: unknown; url?: unknown; tagsRaw?: unknown };
    let parsed: Draft | null = null;
    if (typeof draft === "string") {
      try {
        parsed = JSON.parse(draft) as Draft;
      } catch {
        parsed = null;
      }
    }
    const str = (v: unknown): string => (typeof v === "string" ? v : "");
    const title = str(parsed?.title);
    const text = str(parsed?.text);
    const url = str(parsed?.url);
    const tagsRaw = str(parsed?.tagsRaw);
    const owner = ownerUserId.trim();
    if (owner && (title.trim() || text.trim() || url.trim() || tagsRaw.trim())) {
      const localId = randomUuid();
      const t = nowIso();
      const row: DeviceNote = {
        v: 2,
        local_capture_id: localId,
        origin: "new",
        owner_user_id: owner,
        fields: fieldsFromV1(title, text, url),
        base: null,
        attachments: [],
        rev: 1,
        acked_rev: 0,
        created_at: t,
        updated_at: t,
        status: "idle",
        last_error: null,
      };
      const tags = parseTagsRaw(tagsRaw);
      if (tags.length) row.tags = tags;
      await writeTx("migrate-draft", [COMPOSE_DRAFT_KEY, V2_INDEX], (vals, w) => {
        w.put(rowKey(localId), row);
        addToIndex(vals, w, localId);
        w.del(COMPOSE_DRAFT_KEY);
      });
      emitChange(localId);
    } else if (owner || !(title.trim() || text.trim() || url.trim() || tagsRaw.trim())) {
      await del(COMPOSE_DRAFT_KEY);
    }
  } catch {
    console.warn("lumogis: compose draft could not be converted");
  }
}

const CLEAN_ROW_MAX_AGE_MS = 60 * 60 * 1000;
const MOVED_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;

async function purgeStale(): Promise<void> {
  const now = Date.now();
  const rows = await readAllRows();
  for (const r of rows) {
    if (!isRowClean(r) || isRowOpenInThisTab(r.local_capture_id)) continue;
    if (now - Date.parse(r.updated_at) < CLEAN_ROW_MAX_AGE_MS) continue;
    try {
      await rowTx("purge-stale", r.local_capture_id, [movedKey(r.local_capture_id)], (row, vals, w) => {
        if (!row || !isRowClean(row)) return;
        deleteRowTx(row, vals, w, { leaveMoved: true });
      });
    } catch {
      /* next listing retries */
    }
  }
  try {
    const all = await idbKeys();
    for (const k of all) {
      if (typeof k !== "string" || !k.startsWith(`${CAPTURE_NOTES_PREFIX}moved:`)) continue;
      const v = (await get(k)) as { at?: string } | undefined;
      const at = typeof v?.at === "string" ? Date.parse(v.at) : 0;
      if (!at || now - at > MOVED_MAX_AGE_MS) await del(k);
    }
  } catch {
    /* ignored */
  }
}

/**
 * This member's rows with unsent content, newest edit first. Also moves v1 rows in, and
 * removes clean rows nobody needs any more (1 hour, every owner; not rows open in this tab)
 * and `moved` records older than 7 days.
 */
export async function listDeviceNotes(ownerUserId: string): Promise<DeviceNote[]> {
  await migrateV1Rows(ownerUserId);
  await purgeStale();
  const rows = await readAllRows();
  return rows
    .filter((r) => r.owner_user_id === ownerUserId && !isRowClean(r))
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

/** Cheap check for the 60 s tick: reads the index, and the rows only when the index has any. */
export async function hasDeviceNotesWaiting(ownerUserId: string): Promise<boolean> {
  const ids = await readIndexV2();
  if (ids.length === 0) return false;
  const rows = await readAllRows();
  return rows.some((r) => r.owner_user_id === ownerUserId && !isRowClean(r));
}

// --- the upload protocol -----------------------------------------------------------------------

export type RowOutcome =
  | {
      kind: "uploaded";
      serverId: string;
      sent: Partial<NoteFields>;
      attachments: DeviceAttachment[];
      /** Photos and recordings this run uploaded (`attachments` lists all the row's). */
      uploadedNow: number;
      rejected: string[];
      /** The server id was first learned in this run (the create answered). */
      created: boolean;
      origin: "new" | "edit";
    }
  | { kind: "clean"; serverId: string }
  | {
      kind: "pending";
      serverId?: string;
      reason: "offline" | "unreachable" | "timeout" | "server_error" | "changing";
    }
  | { kind: "failed"; serverId?: string; code: "http" | "conflict"; message: string }
  | { kind: "gone"; serverId: string }
  | { kind: "stopped" }
  | { kind: "skipped"; reason: "not_owner" | "error_code" | "backoff" | "busy" | "missing" | "open" };

export interface SyncDeviceNotesResult {
  uploaded: number;
  failed: number;
  skipped: number;
  stopped: boolean;
  unreachable: boolean;
  rows: Record<string, RowOutcome>;
}

const MISSING_FILE_COPY = "A photo or recording for this note is missing on this device.";
const LEASE_FIRST_MS = 60_000;
const LEASE_SLACK_MS = 30_000;
const REQUEST_TIMEOUT_MS = 30_000;
/** Backoff for one row (here) and for the whole run (the auto-sync hook): 30 s doubling to 15 min. */
export const BACKOFF_FIRST_MS = 30_000;
export const BACKOFF_MAX_MS = 15 * 60_000;
const MAX_FINALISE_PASSES = 3;

/** An upload may take as long as 128 KiB per second needs, never less than two minutes. */
export function uploadTimeoutMs(sizeBytes: number): number {
  return Math.max(120_000, Math.ceil((sizeBytes / (128 * 1024)) * 1000));
}

class RequestTimeout extends Error {}
class RowEnd extends Error {
  constructor(readonly outcome: RowOutcome) {
    super("row end");
  }
}

async function timed<T>(clock: SyncClock, ms: number, fn: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const ctrl = new AbortController();
  const handle = clock.setTimeout(() => ctrl.abort(), ms);
  try {
    return await fn(ctrl.signal);
  } catch (e) {
    if (ctrl.signal.aborted) throw new RequestTimeout();
    throw e;
  } finally {
    clock.clearTimeout(handle);
  }
}

type FailureKind = "unreachable" | "server_error" | "timeout" | "gone" | "stopped" | "conflict" | "http";

function classifyFailure(e: unknown, onCreate: boolean): { kind: FailureKind; message: string } {
  if (e instanceof RequestTimeout) return { kind: "timeout", message: "" };
  if (e instanceof ApiError) {
    const s = e.status;
    const message = formatCaptureErrorMessage(s, e.detail);
    if (s === 401) return { kind: "stopped", message };
    if (s === 404) return { kind: "gone", message };
    if (s === 409 && onCreate) return { kind: "conflict", message };
    if (s === 0 || s === 429 || s === 502 || s === 504) return { kind: "unreachable", message };
    if (s >= 500) return { kind: "server_error", message };
    return { kind: "http", message };
  }
  if (e instanceof TypeError) return { kind: "unreachable", message: "" };
  if (e instanceof DOMException && e.name === "AbortError") return { kind: "timeout", message: "" };
  return { kind: "server_error", message: "" };
}

interface Snapshot {
  rev0: number;
  fields: NoteFields;
  attachments: DeviceAttachment[];
  base: NoteFields | null;
  serverId: string | undefined;
  tags: string[] | undefined;
  fromV1: boolean;
}

function snapshotOf(row: DeviceNote): Snapshot {
  return {
    rev0: row.rev,
    fields: cloneFields(row.fields),
    attachments: row.attachments.map((a) => ({ ...a })),
    base: row.base ? cloneFields(row.base) : null,
    serverId: row.server_capture_id,
    tags: row.tags ? [...row.tags] : undefined,
    fromV1: row.from_v1 === true,
  };
}

function diffAgainstBase(fields: NoteFields, base: NoteFields | null): Partial<NoteFields> {
  const diff: Partial<NoteFields> = {};
  for (const k of NOTE_FIELD_KEYS) {
    if (base === null || fields[k] !== base[k]) (diff as Record<string, unknown>)[k] = fields[k];
  }
  return diff;
}

async function sendRow(
  client: ApiClient,
  owner: string,
  localId: string,
  auto: boolean,
  clock: SyncClock,
): Promise<RowOutcome> {
  if (auto && isRowOpenInThisTab(localId)) return { kind: "skipped", reason: "open" };
  const running = sendsInFlight.get(localId);
  if (running) return running;
  const holder: { p?: Promise<RowOutcome> } = {};
  holder.p = (async () => {
    try {
      return await sendRowInner(client, owner, localId, auto, clock);
    } finally {
      if (sendsInFlight.get(localId) === holder.p) sendsInFlight.delete(localId);
    }
  })();
  sendsInFlight.set(localId, holder.p);
  return holder.p;
}

async function sendRowInner(
  client: ApiClient,
  owner: string,
  localId: string,
  auto: boolean,
  clock: SyncClock,
): Promise<RowOutcome> {
  const sessionIsOwner = (): boolean => client.getSessionUserId() === owner;
  if (!sessionIsOwner()) return { kind: "stopped" };

  // 1. Lease.
  const t0 = clock.now();
  type Acquired = { out: RowOutcome } | { snap: Snapshot };
  const acquired: Acquired = await rowTxLight("lease", localId, (row, w) => {
    if (!row) return { out: { kind: "skipped", reason: "missing" } };
    if (row.owner_user_id !== owner) return { out: { kind: "skipped", reason: "not_owner" } };
    const l = row.sync_lease;
    if (l && l.tab_id !== TAB_ID && l.until > t0) return { out: { kind: "skipped", reason: "busy" } };
    if (auto && row.last_error_code) return { out: { kind: "skipped", reason: "error_code" } };
    if (auto && row.next_attempt_at && row.next_attempt_at > t0) return { out: { kind: "skipped", reason: "backoff" } };
    if (isRowClean(row)) return { out: { kind: "clean", serverId: row.server_capture_id ?? "" } };
    row.status = "syncing";
    row.sync_lease = { tab_id: TAB_ID, until: t0 + LEASE_FIRST_MS };
    w.put(row);
    return { snap: snapshotOf(row) };
  });
  if ("out" in acquired) return acquired.out;
  let snap = acquired.snap;
  const origin = (await readRow(localId))?.origin ?? "new";

  const sent: Partial<NoteFields> = {};
  let created = false;
  let uploadedNow = 0;

  /** Release this tab's lease and apply `mutate`, whatever the session (the lease is ours). */
  const release = async (mutate?: (row: DeviceNote) => void): Promise<void> => {
    await rowTxLight("release", localId, (row, w) => {
      if (!row) return;
      if (!row.sync_lease || row.sync_lease.tab_id === TAB_ID) {
        delete row.sync_lease;
        row.status = "idle";
      }
      mutate?.(row);
      w.put(row);
    });
  };

  const stopRow = async (): Promise<never> => {
    await release();
    throw new RowEnd({ kind: "stopped" });
  };

  /** Renew the lease for this request, check the owner synchronously, send, classify on failure. */
  const call = async <T>(
    timeoutMs: number,
    req: (signal: AbortSignal) => Promise<T>,
  ): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> => {
    const until = clock.now() + timeoutMs + LEASE_SLACK_MS;
    const renewed = await rowTxLight("renew", localId, (row, w) => {
      if (!row) return "missing" as const;
      const l = row.sync_lease;
      if (l && l.tab_id !== TAB_ID && l.until > clock.now()) return "busy" as const;
      row.sync_lease = { tab_id: TAB_ID, until };
      row.status = "syncing";
      w.put(row);
      return "ok" as const;
    });
    if (renewed === "missing") throw new RowEnd({ kind: "skipped", reason: "missing" });
    if (renewed === "busy") throw new RowEnd({ kind: "skipped", reason: "busy" });
    // Same synchronous turn as the request: a member change cannot slip in between.
    if (!sessionIsOwner()) return stopRow();
    try {
      return { ok: true, value: await timed(clock, timeoutMs, req) };
    } catch (e) {
      return { ok: false, error: e };
    }
  };

  /** Settle a request failure: bookkeeping on the row, then the row's outcome. */
  const fail = async (e: unknown, onCreate: boolean): Promise<never> => {
    const f = classifyFailure(e, onCreate);
    const serverId = snap.serverId;
    switch (f.kind) {
      case "stopped":
        await release();
        throw new RowEnd({ kind: "stopped" });
      case "unreachable": {
        await release();
        const offline = typeof navigator !== "undefined" && navigator.onLine === false;
        throw new RowEnd({ kind: "pending", serverId, reason: offline ? "offline" : "unreachable" });
      }
      case "timeout":
      case "server_error": {
        await release((row) => {
          const n = (row.attempt_failures ?? 0) + 1;
          row.attempt_failures = n;
          row.next_attempt_at = clock.now() + Math.min(BACKOFF_FIRST_MS * 2 ** (n - 1), BACKOFF_MAX_MS);
        });
        throw new RowEnd({ kind: "pending", serverId, reason: f.kind });
      }
      case "gone":
        await release((row) => {
          row.last_error_code = "gone";
          row.last_error = f.message;
        });
        throw new RowEnd({ kind: "gone", serverId: serverId ?? "" });
      case "conflict":
      case "http":
        await release((row) => {
          row.last_error_code = f.kind === "conflict" ? "conflict" : "http";
          row.last_error = f.message;
        });
        throw new RowEnd({ kind: "failed", serverId, code: f.kind, message: f.message });
    }
  };

  const markRejected = async (aid: string, message: string): Promise<void> => {
    await rowTxLight("reject", localId, (row, w) => {
      const item = row?.attachments.find((a) => a.local_attachment_id === aid);
      if (!row || !item || item.state !== "pending") return;
      item.state = "rejected";
      item.error = message;
      w.put(row);
    });
  };

  try {
    for (let pass = 0; pass < MAX_FINALISE_PASSES; pass += 1) {
      // 2. Create.
      if (!snap.serverId) {
        const res = await call(REQUEST_TIMEOUT_MS, async (signal) => {
          const r = await client.fetch("/api/v1/captures", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ client_id: localId }),
            signal,
          });
          if (!r.ok) throw await apiErrorFrom(r);
          const body = (await r.json()) as { capture_id: string };
          return { id: body.capture_id, status: r.status };
        });
        if (!res.ok) return await fail(res.error, true);
        const { id, status } = res.value;
        const fieldsAtCreate = snap.fields;
        await rowTxLight("created", localId, (row, w) => {
          if (!row) return;
          row.server_capture_id = id;
          if (status === 201) row.base = cloneFields(EMPTY_FIELDS);
          else if (row.from_v1) {
            row.base = cloneFields(fieldsAtCreate);
            delete row.tags; // the old Web sent them with its create
          }
          w.put(row);
        });
        snap.serverId = id;
        created = true;
        if (status === 201) snap.base = cloneFields(EMPTY_FIELDS);
        else if (snap.fromV1) {
          snap.base = cloneFields(fieldsAtCreate);
          snap.tags = undefined;
        } else snap.base = null;
      }
      const serverId = snap.serverId!;

      // 3. Words.
      const diff = diffAgainstBase(snap.fields, snap.base);
      const sendTags = snap.tags && snap.tags.length > 0;
      if (Object.keys(diff).length > 0 || sendTags) {
        const body: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(diff)) body[k] = v === "" ? null : v;
        if (sendTags) body.tags = snap.tags;
        const res = await call(REQUEST_TIMEOUT_MS, (signal) =>
          patchCapture(client, serverId, body as never, { signal }),
        );
        if (!res.ok) return await fail(res.error, false);
        const merged: NoteFields = { ...(snap.base ?? cloneFields(EMPTY_FIELDS)), ...diff };
        await rowTxLight("base", localId, (row, w) => {
          if (!row) return;
          row.base = cloneFields(merged);
          if (sendTags) delete row.tags;
          w.put(row);
        });
        snap.base = merged;
        if (sendTags) snap.tags = undefined;
        Object.assign(sent, diff);
      }

      // 4. Attachments.
      for (const att of snap.attachments.filter((a) => a.state === "pending")) {
        const cur = (await readRow(localId))?.attachments.find((a) => a.local_attachment_id === att.local_attachment_id);
        if (!cur || cur.state !== "pending") continue; // removed or settled meanwhile
        let blob: Blob | null = null;
        try {
          blob = cur.blob_key ? readStoredBlob(await get(cur.blob_key)) : null;
        } catch {
          blob = null;
        }
        if (!blob) {
          await markRejected(att.local_attachment_id, MISSING_FILE_COPY);
          continue;
        }
        const ext = att.mime_type.split("/")[1] ?? "bin";
        const name = `${att.kind === "image" ? "photo" : "recording"}.${ext === "mp4" && att.kind === "audio" ? "m4a" : ext}`;
        const file = new File([blob], name, { type: att.mime_type });
        const res = await call(uploadTimeoutMs(att.size_bytes), (signal) =>
          uploadCaptureAttachment(client, serverId, file, att.local_attachment_id, { signal }),
        );
        if (!res.ok) {
          const e = res.error;
          if (e instanceof ApiError && (e.status === 413 || e.status === 415 || e.status === 422)) {
            await markRejected(att.local_attachment_id, formatCaptureErrorMessage(e.status, e.detail));
            continue;
          }
          return await fail(e, false);
        }
        const serverAttachmentId = res.value.id;
        uploadedNow += 1;
        const blobKeyToDrop = cur.blob_key;
        const stray = await writeTx("uploaded", [rowKey(localId), ...(blobKeyToDrop ? [blobKeyToDrop] : [])], (vals, w) => {
          const raw = vals.get(rowKey(localId));
          const row = readDeviceNote(raw) ?? undefined;
          const item = row?.attachments.find((a) => a.local_attachment_id === att.local_attachment_id);
          if (row && item) {
            if (item.state !== "pending") return false; // never rejected over uploaded, nor twice
            item.state = "uploaded";
            item.server_attachment_id = serverAttachmentId;
            item.blob_key = null;
            if (blobKeyToDrop) w.del(blobKeyToDrop);
            w.put(rowKey(localId), row);
            return false;
          }
          // The member removed it while it was uploading: nothing keeps it on the device.
          if (blobKeyToDrop) w.del(blobKeyToDrop);
          return true;
        });
        emitChange(localId);
        if (stray && sessionIsOwner()) {
          try {
            await timed(clock, REQUEST_TIMEOUT_MS, () => deleteCaptureAttachment(client, serverId, serverAttachmentId));
          } catch {
            /* best effort: the editor shows it and it can be removed again */
          }
        }
      }

      // 5. Finalise.
      const fin = await rowTxLight("finalise", localId, (row, w) => {
        if (!row) return { done: false as const, missing: true as const };
        const stillPending = row.attachments.some((a) => a.state === "pending");
        if (row.rev === snap.rev0 && !stillPending) {
          row.acked_rev = snap.rev0;
          row.status = "idle";
          if (!row.sync_lease || row.sync_lease.tab_id === TAB_ID) delete row.sync_lease;
          delete row.next_attempt_at;
          delete row.attempt_failures;
          const rejected = row.attachments.filter((a) => a.state === "rejected").map((a) => a.local_attachment_id);
          if (rejected.length > 0) {
            row.last_error_code = "rejected";
          } else if (row.last_error_code === "rejected") {
            delete row.last_error_code;
            row.last_error = null;
          }
          w.put(row);
          return {
            done: true as const,
            attachments: row.attachments.map((a) => ({ ...a })),
            rejected,
          };
        }
        return { done: false as const, missing: false as const, next: snapshotOf(row) };
      });
      if (fin.done) {
        // The member signed out while this upload was in flight: the wipe kept the row because
        // it was still pending, and the server now holds its words, so they leave the device (P12).
        if (!sessionIsOwner()) await purgeSyncedRow(localId).catch(() => undefined);
        return {
          kind: "uploaded",
          serverId,
          sent,
          attachments: fin.attachments,
          uploadedNow,
          rejected: fin.rejected,
          created,
          origin,
        };
      }
      if (fin.missing) return { kind: "skipped", reason: "missing" };
      snap = fin.next;
    }
    await release();
    return { kind: "pending", serverId: snap.serverId, reason: "changing" };
  } catch (e) {
    if (e instanceof RowEnd) return e.outcome;
    await release().catch(() => undefined);
    throw e;
  }
}

/** A one-row transaction for the protocol's own writes: `fn` mutates the row and puts it. */
async function rowTxLight<R>(
  label: string,
  localId: string,
  fn: (row: DeviceNote | undefined, put: { put(row: DeviceNote): void }) => R,
): Promise<R> {
  let wrote = false;
  const out = await writeTx(label, [rowKey(localId)], (vals, w) => {
    const raw = vals.get(rowKey(localId));
    const row = readDeviceNote(raw) ?? undefined;
    return fn(row, {
      put: (r) => {
        wrote = true;
        w.put(rowKey(localId), r);
      },
    });
  });
  if (wrote) emitChange(localId);
  return out;
}

/**
 * Send this member's waiting rows, oldest first (or just `onlyIds`). One row at a time; a row
 * already being sent in this tab is awaited, and across tabs the row's lease serialises.
 * Owner rule (LUM-886): `client.getSessionUserId() === ownerUserId` is checked synchronously
 * before every request and before every row write; a mismatch stops the run.
 */
export async function syncDeviceNotes(
  client: ApiClient,
  ownerUserId: string,
  opts: { onlyIds?: readonly string[]; clock?: SyncClock } = {},
): Promise<SyncDeviceNotesResult> {
  const clock = opts.clock ?? realClock;
  const result: SyncDeviceNotesResult = {
    uploaded: 0,
    failed: 0,
    skipped: 0,
    stopped: false,
    unreachable: false,
    rows: {},
  };
  const auto = !opts.onlyIds;
  await migrateV1Rows(ownerUserId);
  let ids: string[];
  if (opts.onlyIds) ids = [...opts.onlyIds];
  else {
    const rows = (await readAllRows()).filter((r) => r.owner_user_id === ownerUserId && !isRowClean(r));
    rows.sort((a, b) => a.updated_at.localeCompare(b.updated_at));
    ids = rows.map((r) => r.local_capture_id);
  }
  for (const id of ids) {
    if (client.getSessionUserId() !== ownerUserId) {
      result.stopped = true;
      break;
    }
    const outcome = await sendRow(client, ownerUserId, id, auto, clock);
    result.rows[id] = outcome;
    if (outcome.kind === "uploaded") result.uploaded += 1;
    else if (outcome.kind === "failed" || outcome.kind === "gone") result.failed += 1;
    else if (outcome.kind === "skipped") result.skipped += 1;
    if (outcome.kind === "stopped") {
      result.stopped = true;
      break;
    }
    if (outcome.kind === "pending" && (outcome.reason === "unreachable" || outcome.reason === "offline")) {
      result.unreachable = true;
      break;
    }
  }
  return result;
}
