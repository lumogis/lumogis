// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Client-state boundary (LUM-886): which browser state belongs to the signed-in
// household member, and what is removed when a member's session ends or a different
// member signs in on the same device.
//
// This module is the ONLY place that decides sign-out cleanup. Every new per-member
// client store registers here: an ephemeral store adds a step to
// `wipeMemberClientState`; an "only copy" store (the capture outbox) carries an owner id
// and filters by it instead (its clean rows, which the server already has, are still wiped). `tests/auth/storageInventory.test.ts` fails CI when a new
// file touches browser storage without being classified.
//
// NEVER call `sessionStorage.clear()`, `localStorage.clear()` or idb-keyval `clear()`
// here or anywhere in `src/`: they would destroy `lumogis_login_flash` (the password
// change message), theme/sidebar preferences and the capture outbox, which can hold the
// only copy of an unsynced capture. Remove keys by name or prefix only.
//
// Temporary chat (LUM-1014): React state inside `ChatPage` only — no module store, no storage,
// no drafts; dropped when `RequireAuth` unmounts the page. Adding any store for it needs a step here.
//
// Imports only pure store helpers and TanStack types — no React.
//
// LUM-897 — session epoch. Wiping the query cache is not enough: TanStack still runs a
// mutation's onSuccess / onError after its component unmounted and after the mutation
// cache was cleared, and those callbacks write with the client they captured. So every
// wipe ends the client's session epoch, and the members' pages never get the raw client:
// `AuthProvider` hands them a `sessionScopedQueryClient` handle, renewed per session, whose
// data writes are dropped once its epoch has ended.

import { hashKey, type QueryClient, type QueryKey } from "@tanstack/react-query";

import {
  deleteOwnWebPushRowForSubscription,
  getVapidPublicKey,
  subscribeWebPushOnce,
  webPushMaterial,
  type WebPushChoices,
} from "../api/webPush";
import type { ApiClient } from "../api/client";
import { clearInviteOnboardingHint } from "../api/invites";
import { clearCachedEmailActivated } from "../features/email/activation";
import { clearOnlineWeekSeen } from "../features/me/onlineWeekSeen";
import { clearPersistedThreads } from "../features/chat/threadStore";
import { setLastOpenConversationId } from "../features/chat/useConversations";
import { purgeCleanRows, resetCaptureNotesModuleState } from "../pwa/captureOutbox";
import { clearAllDrafts } from "../pwa/drafts";
import { clearShareOwner } from "../pwa/shareInbox";
import { clearPersistedQueryCache } from "../pwa/queryPersistence";
import {
  closeShownNotifications,
  createBrowserPushSubscription,
  getExistingBrowserPushSubscription,
  isWebPushSupported,
  unsubscribeBrowserPush,
} from "../pwa/webPushBrowser";
import { detectPlatform } from "../pwa/install/platform";

/** Device marker: the member who last completed a sign-in reconcile. User id only. */
export const LAST_SIGNED_IN_USER_KEY = "lumogis:last-signed-in-user";
/** Per-tab owner tag (sessionStorage, survives a reload — D12). User id only. */
export const TAB_OWNER_KEY = "lumogis:tab-owner";
/** Cross-tab sign-out signal (D13): a fresh random nonce, no user data. */
export const SIGNED_OUT_PING_KEY = "lumogis:signed-out-ping";
/**
 * Members whose push was on in this browser when they logged out, with their choices:
 * `{ [userId]: { notify_on_signals, notify_on_shared_scope } }` (LUM-933). Kept across members on
 * purpose: only the same member's next sign-in reads and removes their own entry.
 */
export const PUSH_RESTORE_KEY = "lumogis:push-restore";
/**
 * LUM-1215: a sign-in was made inside this iOS Home Screen app. No user data, kept at sign-out.
 * Browser tabs never write it, so it stays absent even if iOS copied their storage into the app.
 */
export const OWN_SIGN_IN_KEY = "lumogis:own-sign-in";

const DEFAULT_BROWSER_TIMEOUT_MS = 1000;
const DEFAULT_SERVER_TIMEOUT_MS = 2500;
const IDB_WIPE_TIMEOUT_MS = 5000;

export interface WipeOptions {
  /** Keep this one query (the reconcile keeps `['auth','me']`). Omit → full `queryClient.clear()`. */
  keepQueryKey?: QueryKey;
}

/** `complete` is false when any step failed (the failure is swallowed, never thrown). */
export interface WipeResult {
  complete: boolean;
}

// --- session epoch (LUM-897) ------------------------------------------------

const sessionEpochs = new WeakMap<QueryClient, number>();

function epochOf(queryClient: QueryClient): number {
  return sessionEpochs.get(queryClient) ?? 0;
}

/**
 * Methods of a session handle that put data into the cache, with what they return once
 * the handle's session has ended. Covers every `src/` writer (all go through
 * `useQueryClient()`). Not covered, by design: reaching past the handle
 * (`getQueryCache().find(…).setData`) and `fetchQuery` / `prefetchQuery` (their queryFn
 * runs under the next member's token, so it fetches that member's own data). Invalidate
 * and refetch calls stay live for the same reason.
 */
const SESSION_GUARDED_WRITES: Record<string, () => unknown> = {
  setQueryData: () => undefined,
  setQueriesData: () => [],
};

/**
 * A handle on `queryClient` for one member's session. It reads and subscribes like the
 * client itself, but `setQueryData` / `setQueriesData` do nothing once a wipe has run
 * since the handle was made, so a slow callback of the previous member cannot write into
 * the next member's cache. Make a new handle after each wipe; `instanceof QueryClient`
 * still holds.
 */
export function sessionScopedQueryClient(queryClient: QueryClient): QueryClient {
  const epoch = epochOf(queryClient);
  const bound = new WeakMap<object, unknown>();
  return new Proxy(queryClient, {
    get(target, prop) {
      // QueryClient keeps its state in #private fields, so methods must run on the target.
      const value: unknown = Reflect.get(target, prop, target);
      if (typeof value !== "function") return value;
      const cached = bound.get(value);
      if (cached) return cached;
      const method = value as (...args: unknown[]) => unknown;
      const fallback = typeof prop === "string" ? SESSION_GUARDED_WRITES[prop] : undefined;
      const fn = fallback
        ? (...args: unknown[]) => (epochOf(target) === epoch ? method.apply(target, args) : fallback())
        : method.bind(target);
      bound.set(value, fn);
      return fn;
    },
  });
}

// --- wipe -------------------------------------------------------------------

// Wipes are serialised by mode: a sign-out wipe ("full") must still `clear()` everything
// when it arrives during a reconcile wipe ("keep:…"), and a reconcile wipe must still
// keep the new member's `/me` when it arrives during a sign-out wipe.
let wipeTail: Promise<unknown> = Promise.resolve();
let lastWipe: { mode: string; promise: Promise<WipeResult> } | null = null;

function warnStep(step: string): void {
  // Step name only — never a key, a value or a user id.
  console.warn("lumogis: client-state wipe step failed", step);
}

async function runWipe(queryClient: QueryClient, opts: WipeOptions | undefined): Promise<WipeResult> {
  let complete = true;
  const step = async (name: string, fn: () => boolean | void | Promise<boolean | void>): Promise<void> => {
    try {
      const ok = await fn();
      if (ok === false) {
        complete = false;
        warnStep(name);
      }
    } catch {
      complete = false;
      warnStep(name);
    }
  };

  const keep = opts?.keepQueryKey;
  await step("threads", () => clearPersistedThreads());
  // LUM-994: the id of the open chat is kept in memory so Chat reopens it; the next member must not be sent into it.
  await step("lastOpenChat", () => setLastOpenConversationId(null));
  // Bounded: a hung IndexedDB open must not wedge every later wipe, the splash or login.
  await step("drafts", () => bounded(clearAllDrafts(), IDB_WIPE_TIMEOUT_MS, false));
  // LUM-977 step 2b: this tab forgets the auto-sync's single-flight and backoff, so the next member's
  // trigger never receives the previous member's run; then every clean note row goes (rows with
  // unsent content stay: they can be the only copy, and stay tagged with their owner).
  await step("capture-notes-state", () => {
    resetCaptureNotesModuleState();
  });
  await step("capture-notes-clean", () => bounded(purgeCleanRows(), IDB_WIPE_TIMEOUT_MS, false));
  // LUM-978: the next share must not be stamped with the member who left. Waiting shares stay (they
  // are the only copy) and stay tagged with their owner.
  await step("share-owner", () => bounded(clearShareOwner().then(() => true), IDB_WIPE_TIMEOUT_MS, false));
  await step("queries", () => {
    if (keep) {
      const keepHash = hashKey(keep);
      queryClient.removeQueries({ predicate: (q) => hashKey(q.queryKey) !== keepHash });
      queryClient.getMutationCache().clear();
    } else {
      queryClient.clear();
    }
  });
  await step("query-cache", () => clearPersistedQueryCache());
  await step("email-hint", () => clearCachedEmailActivated());
  await step("online-week-seen", () => clearOnlineWeekSeen());
  if (!keep) {
    // Full (sign-out) wipe only: the reconcile must keep the invite hint, because
    // `InviteRedemptionPage` writes it for the invitee just after `adoptSession`.
    await step("invite-hint", () => clearInviteOnboardingHint());
  }
  return { complete };
}

/** Remove the previous member's ephemeral state. Single-flight per mode. Never throws. */
export function wipeMemberClientState(queryClient: QueryClient, opts?: WipeOptions): Promise<WipeResult> {
  // LUM-897: end the session epoch first, synchronously. A stale write that lands before
  // the "queries" step below is removed by it; one that lands later is dropped.
  sessionEpochs.set(queryClient, epochOf(queryClient) + 1);
  const mode = opts?.keepQueryKey ? `keep:${hashKey(opts.keepQueryKey)}` : "full";
  if (lastWipe && lastWipe.mode === mode) return lastWipe.promise;

  const promise: Promise<WipeResult> = wipeTail.then(() => runWipe(queryClient, opts)).catch(
    () => ({ complete: false }),
  );
  wipeTail = promise;
  const entry = { mode, promise };
  lastWipe = entry;
  void promise.then(() => {
    if (lastWipe === entry) lastWipe = null;
  });
  return promise;
}

// --- cross-tab sign-out (D13) -------------------------------------------------

function randomNonce(): string {
  try {
    const id = globalThis.crypto?.randomUUID?.();
    if (id) return id;
  } catch {
    /* insecure context */
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

/** Explicit logout only: other tabs of this browser sign out. Errors ignored. */
export function pingSignedOut(): void {
  try {
    globalThis.localStorage?.setItem(SIGNED_OUT_PING_KEY, randomNonce());
  } catch {
    /* storage disabled */
  }
}

/** D13 decision for one `storage` event. Pure; `AuthProvider` performs the sign-out. */
export function isCrossTabSignOut(
  ev: Pick<StorageEvent, "key" | "newValue">,
  reconciledUserId: string | null,
): boolean {
  if (reconciledUserId === null) return false;
  if (ev.key === SIGNED_OUT_PING_KEY) return true;
  return ev.key === LAST_SIGNED_IN_USER_KEY && ev.newValue !== null && ev.newValue !== reconciledUserId;
}

/** The shared keys as this tab saw them when its member was reconciled. */
export interface SessionMarks {
  marker: string | null;
  tabOwner: string | null;
  ping: string | null;
}

/** Read the marks now; `null` when browser storage is unreadable. */
export function readSessionMarks(): SessionMarks | null {
  try {
    return {
      marker: globalThis.localStorage.getItem(LAST_SIGNED_IN_USER_KEY),
      tabOwner: globalThis.sessionStorage.getItem(TAB_OWNER_KEY),
      ping: globalThis.localStorage.getItem(SIGNED_OUT_PING_KEY),
    };
  } catch {
    return null;
  }
}

/**
 * LUM-933: did this tab miss the end of its session? A tab in the back/forward cache, or a frozen
 * one, gets no `storage` events, so it compares the marks when it comes back. Only a CHANGE since
 * the reconcile counts: an incomplete wipe leaves the previous member's marker in place, and that
 * must not sign the present member out each time they return to the tab. Pure.
 */
export function isSessionOver(userId: string, atReconcile: SessionMarks | null, now: SessionMarks | null): boolean {
  if (!atReconcile || !now) return false;
  if (now.ping !== atReconcile.ping) return true;
  const movedOn = (then: string | null, current: string | null): boolean =>
    current !== null && current !== userId && current !== then;
  return movedOn(atReconcile.marker, now.marker) || movedOn(atReconcile.tabOwner, now.tabOwner);
}

// --- bounded helpers ------------------------------------------------------------

function bounded<T>(work: Promise<T>, ms: number, fallback: T): Promise<T> {
  return new Promise<T>((resolve) => {
    const timer = setTimeout(() => resolve(fallback), ms);
    work.then(
      (v) => {
        clearTimeout(timer);
        resolve(v);
      },
      () => {
        clearTimeout(timer);
        resolve(fallback);
      },
    );
  });
}

async function currentBrowserSubscription(ms: number): Promise<PushSubscription | null> {
  return bounded(getExistingBrowserPushSubscription(), ms, null);
}

// --- push restore (LUM-933) ---------------------------------------------------------

type PushRestoreMap = Record<string, WebPushChoices>;

function readPushRestore(): PushRestoreMap {
  try {
    const raw: unknown = JSON.parse(globalThis.localStorage.getItem(PUSH_RESTORE_KEY) ?? "{}");
    return raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as PushRestoreMap) : {};
  } catch {
    return {};
  }
}

function setPushRestore(userId: string, choices: WebPushChoices | null): void {
  try {
    const rest = Object.entries(readPushRestore()).filter(([id]) => id !== userId);
    if (choices) rest.push([userId, choices]);
    if (rest.length === 0) globalThis.localStorage.removeItem(PUSH_RESTORE_KEY);
    else globalThis.localStorage.setItem(PUSH_RESTORE_KEY, JSON.stringify(Object.fromEntries(rest)));
  } catch {
    /* storage disabled: push stays off until the member turns it on */
  }
}

interface PushRestoreRun {
  controller: AbortController;
  done: Promise<boolean>;
}
let pushRestoreRun: PushRestoreRun | null = null;

/**
 * Stop a restore that is still running and wait (bounded) until it has cleaned up. Everything that
 * changes who owns this browser's push calls this first: logout, the next member's sign-in, and a
 * member's own change in Settings. So a late restore never undoes what they did.
 */
async function stopPushRestore(ms: number): Promise<void> {
  const run = pushRestoreRun;
  if (!run) return;
  pushRestoreRun = null;
  run.controller.abort();
  await bounded(run.done, ms, false);
}

/**
 * The signed-in member turned on, changed or removed browser notifications by hand (Settings →
 * Notifications): that choice wins, so the one saved at their last logout is dropped, also when the
 * change itself then fails. Never throws.
 */
export async function forgetPushRestore(client: ApiClient): Promise<void> {
  const userId = client.getSessionUserId();
  if (userId !== null) setPushRestore(userId, null);
  await stopPushRestore(DEFAULT_BROWSER_TIMEOUT_MS);
}

async function runPushRestore(client: ApiClient, userId: string, signal: AbortSignal): Promise<boolean> {
  const live = (): boolean => !signal.aborted && client.getSessionUserId() === userId;
  let sub: PushSubscription | null = null;
  let sent = false;
  let restored = false;
  try {
    const saved = readPushRestore();
    const choices = Object.hasOwn(saved, userId) ? saved[userId] : undefined;
    if (!choices || !isWebPushSupported() || Notification.permission !== "granted") return false;
    const { public_key } = await getVapidPublicKey(client);
    if (!live()) return false;
    sub = await createBrowserPushSubscription(public_key);
    const material = webPushMaterial(sub);
    if (live() && material) {
      sent = true;
      const ok = await subscribeWebPushOnce(
        client,
        {
          ...material,
          user_agent: navigator.userAgent.slice(0, 256),
          notify_on_signals: choices.notify_on_signals === true,
          notify_on_shared_scope: choices.notify_on_shared_scope === true,
        },
        signal,
      );
      restored = ok && live();
      if (restored) setPushRestore(userId, null);
    }
  } catch {
    /* the entry stays, so the next load tries again */
  }
  // The session ended meanwhile. Once the request went out, the server may hold a row for this
  // member, so the browser must drop the subscription. Before that there is no row, and when
  // somebody else is signed in by now the browser's one subscription may be theirs: leave it.
  if (!live() && (sent || client.getSessionUserId() === null)) await unsubscribeBrowserPush(sub);
  return restored;
}

/**
 * After a sign-in reconcile: turn push back on when this same member had it on in this browser at
 * their last logout and the browser still allows notifications. Never asks for permission. A
 * failure keeps the entry, so the next load tries again, unless the member changes notifications
 * by hand first (`forgetPushRestore`). Resolves true when push is back on. Never throws. Runs in
 * the background: nothing may wait for it without a bound (the wait for the push worker can hang).
 */
export async function restorePushForMember(client: ApiClient, userId: string): Promise<boolean> {
  await stopPushRestore(DEFAULT_BROWSER_TIMEOUT_MS);
  if (client.getSessionUserId() !== userId) return false;
  const controller = new AbortController();
  const run: PushRestoreRun = { controller, done: runPushRestore(client, userId, controller.signal) };
  pushRestoreRun = run;
  const restored = await run.done;
  if (pushRestoreRun === run) pushRestoreRun = null;
  return restored;
}

// --- the iOS Home Screen app's own sign-in (LUM-1215) --------------------------------

function isIosHomeScreenApp(): boolean {
  const platform = detectPlatform();
  return platform.os === "ios" && platform.standalone;
}

/** A sign-in was just made here. Never throws. */
export function markOwnSignIn(): void {
  try {
    if (isIosHomeScreenApp()) globalThis.localStorage.setItem(OWN_SIGN_IN_KEY, "1");
  } catch {
    /* storage disabled: the app asks for the sign-in again at its next cold start */
  }
}

/**
 * iOS copies the browser's cookies into a Home Screen app when it is added. True while the app has
 * no sign-in of its own, so its refresh cookie, if any, is the browser's. False when storage cannot
 * be read. Never throws.
 */
export function holdsCopiedSignIn(): boolean {
  try {
    return isIosHomeScreenApp() && globalThis.localStorage.getItem(OWN_SIGN_IN_KEY) === null;
  } catch {
    return false;
  }
}

// --- push teardown (explicit logout) ---------------------------------------------

/**
 * Explicit logout only, before `POST /auth/logout` (the access token is still live).
 * Deletes this member's server row for the browser's push subscription when the session
 * is valid or refreshable, closes notifications on screen, and ALWAYS unsubscribes the
 * browser. When the server confirms the row is gone, the member's choices are kept for their
 * next sign-in here (`restorePushForMember`); a browser they had already removed in Settings has
 * no row, so it stays off. Every step is bounded and failures are ignored. Never throws.
 */
export async function teardownPushForLogout(
  client: ApiClient,
  opts: { serverTimeoutMs?: number; browserTimeoutMs?: number } = {},
): Promise<void> {
  const browserMs = opts.browserTimeoutMs ?? DEFAULT_BROWSER_TIMEOUT_MS;
  const serverMs = opts.serverTimeoutMs ?? DEFAULT_SERVER_TIMEOUT_MS;
  try {
    await stopPushRestore(browserMs);
    const sub = await currentBrowserSubscription(browserMs);
    if (!sub) return;

    const userId = client.getSessionUserId();
    const controller = new AbortController();
    const serverStep = async (): Promise<void> => {
      let out = await deleteOwnWebPushRowForSubscription(client, sub, controller.signal);
      if (out === "unauthorized") {
        // Idle device: the 900 s access token expired but the refresh session may live.
        // `tryRefresh` is identity-checked (D15) and never fires `onAuthExpired`.
        const refreshed = await client.tryRefresh({ whileSigningOut: true });
        if (refreshed) out = await deleteOwnWebPushRowForSubscription(client, sub, controller.signal);
      }
      if (userId !== null && typeof out === "object") setPushRestore(userId, out.deleted);
    };
    await bounded(
      serverStep().catch(() => undefined),
      serverMs,
      undefined,
    );
    controller.abort();

    await bounded(closeShownNotifications(), browserMs, undefined);
    await bounded(unsubscribeBrowserPush(sub), browserMs, false);
  } catch {
    /* never block logout */
  }
}

// --- sign-in reconcile --------------------------------------------------------------

function readMarker(): { ok: true; value: string | null } | { ok: false } {
  try {
    return { ok: true, value: globalThis.localStorage.getItem(LAST_SIGNED_IN_USER_KEY) };
  } catch {
    return { ok: false };
  }
}

function readTabOwner(): string | null {
  try {
    return globalThis.sessionStorage.getItem(TAB_OWNER_KEY);
  } catch {
    return null;
  }
}

/**
 * LUM-933: what belongs to this tab alone, dropped before a tab whose session ended loads again:
 * its chat threads and its owner tag. The next boot's reconcile then goes by the browser's marker,
 * so it leaves the present member's drafts and push alone, and still wipes for anyone else.
 */
export function forgetTabState(): void {
  clearPersistedThreads();
  try {
    globalThis.sessionStorage.removeItem(TAB_OWNER_KEY);
  } catch {
    /* ignored */
  }
}

function writeOwnerKeys(userId: string): void {
  try {
    globalThis.localStorage.setItem(LAST_SIGNED_IN_USER_KEY, userId);
  } catch {
    /* ignored */
  }
  try {
    globalThis.sessionStorage.setItem(TAB_OWNER_KEY, userId);
  } catch {
    /* ignored */
  }
}

/**
 * Run before `RequireAuth` renders children for `userId`. Wipes the previous member's
 * ephemeral state (keeping `['auth','me']`) when the device marker, this tab's owner tag
 * or this provider's previous user says someone else was here — or when the marker is
 * absent (unknown previous member: fail closed). Then closes shown notifications and
 * unsubscribes any leftover browser push subscription. Never throws.
 */
export async function reconcileSignedInMember(
  userId: string,
  opts: {
    queryClient: QueryClient;
    previousUserIdInTab: string | null;
    keepQueryKey: QueryKey;
    browserTimeoutMs?: number;
  },
): Promise<{ wiped: boolean; complete: boolean }> {
  // Reads happen synchronously, before the first await (StrictMode runs this twice).
  const marker = readMarker();
  const tabOwner = readTabOwner();
  const markerMismatch = marker.ok ? marker.value !== userId : tabOwner !== userId;
  const mustWipe =
    markerMismatch ||
    (tabOwner !== null && tabOwner !== userId) ||
    (opts.previousUserIdInTab !== null && opts.previousUserIdInTab !== userId);

  // A restore still running for the previous member finishes its clean-up before this member can
  // turn push on, so it never drops this member's subscription.
  await stopPushRestore(opts.browserTimeoutMs ?? DEFAULT_BROWSER_TIMEOUT_MS);

  let complete = true;
  if (mustWipe) {
    try {
      complete = (await wipeMemberClientState(opts.queryClient, { keepQueryKey: opts.keepQueryKey })).complete;
    } catch {
      complete = false;
    }
    const ms = opts.browserTimeoutMs ?? DEFAULT_BROWSER_TIMEOUT_MS;
    await bounded(closeShownNotifications(), ms, undefined);
    const sub = await currentBrowserSubscription(ms);
    await bounded(unsubscribeBrowserPush(sub), ms, false);
  }
  // An incomplete wipe leaves both keys as they were, so the next sign-in or reload retries.
  // Known gap (LUM-886 verify): skipping the marker write also skips the D13 `storage`
  // event, so another live tab still holding the previous member is not signed out at
  // once; it is caught at its next refresh (D15, ≤ the access-token TTL) or reconcile.
  // Only reachable when IndexedDB fails, which also re-wipes on every load here.
  if (!mustWipe || complete) writeOwnerKeys(userId);
  return { wiped: mustWipe, complete: !mustWipe || complete };
}

/** Vitest only: reset the wipe serialisation state. */
export function __resetClientStateBoundaryForTests(): void {
  wipeTail = Promise.resolve();
  lastWipe = null;
  pushRestoreRun = null;
}
