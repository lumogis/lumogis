// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shared setup for the notes page and editor component tests (LUM-977 step 2b): a real
// AuthProvider and router over the in-memory capture server (`tests/pwa/fakeCaptureServer.ts`),
// plus the list, older-notes and `/auth/me` answers it does not give, and the real device-note
// store on fake-indexeddb.

/* eslint-disable react-refresh/only-export-components -- a test harness, never hot-reloaded */
import { act, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { onlineManager } from "@tanstack/react-query";
import { delMany, keys } from "idb-keyval";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { vi } from "vitest";

import type { CaptureListItem } from "../../../src/api/captures";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider, useAuth } from "../../../src/auth/AuthProvider";
import { AppShell } from "../../../src/components/AppShell";
import { buildShellNav } from "../../../src/components/shell/navItems";
import { CapturePage } from "../../../src/features/capture/CapturePage";
import { NoteEditorPage } from "../../../src/features/capture/NoteEditorPage";
import { __setNoteEngineOptionsForTests, __setNoteOpenTimeoutForTests } from "../../../src/features/capture/noteEditorSupport";
import { __resetCaptureNotesForTests } from "../../../src/pwa/captureOutbox";
import { createFakeCaptureServer, type FakeCaptureServer } from "../../pwa/fakeCaptureServer";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

export const OWNER = "u1";

export function setNavigatorOnline(on: boolean): void {
  onlineManager.setOnline(on);
  Object.defineProperty(window.navigator, "onLine", { configurable: true, writable: true, value: on });
  window.dispatchEvent(new Event(on ? "online" : "offline"));
}

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export interface Harness {
  server: FakeCaptureServer;
  client: ApiClient;
  /** Every GET /api/v1/captures (list) URL, in order. */
  listCalls: string[];
  /** Every GET /api/v1/captures/<id> (detail) path. */
  detailCalls: string[];
  /** The older-notes count the server reports (0 = none). */
  older: number;
  olderAnswers: boolean[];
  /** Explicit list rows; when null the list is built from the fake server's notes (newest first). */
  listItems: CaptureListItem[] | null;
  /** A search (`?q=`) answers 500 while set, as a broken database would. */
  searchFails?: boolean;
  /** The list (no `q`) answers 500 while set. */
  listFails?: boolean;
  /** What POST …/learn answers; `learned` on the server side is set through `detailPatch`. */
  learnStatus?: string;
  /** Rows the transcribe route was asked for. */
  transcribed: string[];
  /** All requests as "METHOD path". */
  log: string[];
  /** Fields merged into a note's detail answer (recall_state, transcripts, ...). */
  detailPatch: Record<string, Record<string, unknown>>;
}

export function listItem(over: Partial<CaptureListItem> & { id: string }): CaptureListItem {
  return {
    capture_type: "text",
    title: null,
    text: null,
    url: null,
    status: "indexed",
    in_chat: true,
    recall_state: "current",
    pinned: false,
    learned: false,
    attachment_count: 0,
    transcript_count: 0,
    link_not_read: false,
    created_at: "2026-12-08T10:00:00Z",
    updated_at: "2026-12-08T10:00:00Z",
    ...over,
  };
}

export function makeHarness(): Harness {
  const server = createFakeCaptureServer();
  const tokens = new AccessTokenStore();
  tokens.set("tok");
  const h: Harness = {
    server,
    client: undefined as unknown as ApiClient,
    listCalls: [],
    detailCalls: [],
    older: 0,
    olderAnswers: [],
    listItems: null,
    transcribed: [],
    log: [],
    detailPatch: {},
  };
  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://fake.test");
    const path = url.pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    if (path.includes("/auth/me")) return json(200, { id: OWNER, email: "alice@home.lan", role: "user" });
    h.log.push(`${method} ${path}`);
    if (path === "/api/v1/captures" && method === "GET") {
      h.listCalls.push(url.search);
      if (h.listFails && !url.searchParams.has("q")) return json(500, { detail: "Internal Server Error" });
      if (h.searchFails && url.searchParams.has("q")) return json(500, { detail: "Internal Server Error" });
      const limit = Number(url.searchParams.get("limit") ?? 30);
      const offset = Number(url.searchParams.get("offset") ?? 0);
      const all =
        h.listItems ??
        Array.from(server.notes.values())
          .reverse()
          .map((n) =>
            listItem({
              id: n.id,
              title: n.title,
              text: n.text,
              url: n.url,
              in_chat: n.in_chat,
              pinned: n.pinned,
              attachment_count: n.attachments.length,
            }),
          );
      return json(200, { captures: all.slice(offset, offset + limit), total: all.length, limit, offset });
    }
    if (path === "/api/v1/captures/older-notes") {
      if (method === "POST") {
        const body = JSON.parse(String(init?.body)) as { use_in_chat: boolean };
        h.olderAnswers.push(body.use_in_chat);
        const n = h.older;
        h.older = 0;
        return json(200, { count: n });
      }
      return json(200, { count: h.older });
    }
    if (/\/learn$/.test(path) && method === "POST") {
      return json(202, { status: h.learnStatus ?? "queued" });
    }
    if (/\/transcribe$/.test(path) && method === "POST") {
      const body = JSON.parse(String(init?.body)) as { attachment_id?: string };
      h.transcribed.push(body.attachment_id ?? "");
      return json(200, {
        id: "tr-1",
        attachment_id: body.attachment_id ?? "",
        transcript_provenance: "server_stt",
        transcript_status: "complete",
        transcript_text: "hello transcript",
        created_at: "2026-12-08T10:05:00Z",
      });
    }
    if (/^\/api\/v1\/captures\/[^/]+\/attachments\/[^/]+$/.test(path) && method === "GET") {
      return new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "Content-Type": "image/png" } });
    }
    if (/^\/api\/v1\/captures\/[^/]+$/.test(path) && method === "GET") {
      h.detailCalls.push(path);
      const res = await server.fetch(input, init);
      const id = decodeURIComponent(path.split("/").pop() ?? "");
      const patch = h.detailPatch[id];
      if (!patch || !res.ok) return res;
      return json(200, { ...((await res.json()) as Record<string, unknown>), ...patch });
    }
    return server.fetch(input, init);
  };
  h.client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  return h;
}

export async function wipeDevice(): Promise<void> {
  const all = await keys();
  const mine = all.filter(
    (k) =>
      typeof k === "string" &&
      (k.startsWith("lumogis:capture-notes:") || k.startsWith("lumogis:capture-outbox:") || k.startsWith("lumogis:draft:") || k.startsWith("lumogis:share-")),
  );
  if (mine.length) await delMany(mine);
}

/** Per-test setup: a clean device, an online browser, short debounces. */
export async function resetCaptureTest(): Promise<void> {
  // The previous test's editor closes asynchronously after its unmount (a last row write); let it
  // land before the device is wiped, so it cannot leak into this test.
  await new Promise((r) => setTimeout(r, 60));
  __resetCaptureNotesForTests();
  await wipeDevice();
  seedSignedInDevice(OWNER);
  setNavigatorOnline(true);
  __setNoteEngineOptionsForTests({ localDebounceMs: 20, syncDebounceMs: 60, syncMaxWaitMs: 400 });
  __setNoteOpenTimeoutForTests(undefined);
}

export function LocationProbe(): JSX.Element {
  const loc = useLocation();
  return (
    <span data-testid="location" data-state={JSON.stringify(loc.state ?? null)}>
      {loc.pathname}
      {loc.search}
      {loc.hash}
    </span>
  );
}

let navigateImpl: ((to: string) => void) | null = null;

function NavProbe(): null {
  const navigate = useNavigate();
  navigateImpl = (to) => void navigate(to);
  return null;
}

/** Go to a route from outside the page (the nav rail, a link). */
export async function goTo(path: string): Promise<void> {
  await act(async () => {
    navigateImpl?.(path);
  });
}

function Ready(): JSX.Element | null {
  const { status } = useAuth();
  return status === "authenticated" ? <span data-testid="reconciled" /> : null;
}

function AppRoutes(): JSX.Element {
  return (
    <Routes>
      <Route path="/capture" element={<CapturePage />} />
      <Route path="/capture/new" element={<NoteEditorPage />} />
      <Route path="/capture/device/:localId" element={<NoteEditorPage />} />
      <Route path="/capture/:captureId" element={<NoteEditorPage />} />
      <Route path="*" element={<span data-testid="elsewhere" />} />
    </Routes>
  );
}

export function renderCapture(
  h: Harness,
  entries: Array<string | { pathname: string; state?: unknown }> = ["/capture"],
  opts: { shell?: boolean; strict?: boolean } = {},
) {
  const body = opts.shell ? (
    <AppShell
      nav={buildShellNav({ emailActive: false, canAct: false, isAdmin: false })}
      activeKey="capture"
      onNavigate={() => undefined}
    >
      <AppRoutes />
    </AppShell>
  ) : (
    <AppRoutes />
  );
  const tree = (
    <MemoryRouter initialEntries={entries}>
      <AuthProvider client={h.client} skipRefreshOnMount>
        <Ready />
        <LocationProbe />
        <NavProbe />
        {body}
      </AuthProvider>
    </MemoryRouter>
  );
  return render(opts.strict ? <StrictMode>{tree}</StrictMode> : tree);
}

export async function signedIn(): Promise<void> {
  await screen.findByTestId("reconciled");
}

export const where = (): string => screen.getByTestId("location").textContent ?? "";

export async function waitForStatus(re: RegExp): Promise<void> {
  await waitFor(() => expect(screen.getByTestId("note-status").textContent ?? "").toMatch(re));
}

export function requestsOf(h: Harness, method: string, re: RegExp): FakeCaptureServer["requests"] {
  return h.server.requests.filter((r) => r.method === method && re.test(r.path));
}

export const png = (n = 8): File => new File([new Uint8Array(n).fill(7)], "p.png", { type: "image/png" });

export function stubObjectUrls(): { created: string[]; revoked: string[] } {
  const created: string[] = [];
  const revoked: string[] = [];
  let n = 0;
  vi.stubGlobal("URL", Object.assign(URL, {
    createObjectURL: () => {
      n += 1;
      const u = `blob:test/${n}`;
      created.push(u);
      return u;
    },
    revokeObjectURL: (u: string) => {
      revoked.push(u);
    },
  }));
  return { created, revoked };
}

import { expect } from "vitest";

/**
 * Sign in online, then lose the connection (a fresh start offline stops at the start screen:
 * sign-in needs the server), then open `goto` if given.
 */
export async function renderThenOffline(
  h: Harness,
  entries: Array<string | { pathname: string; state?: unknown }> = ["/capture"],
  opts: { shell?: boolean; strict?: boolean; goto?: string } = {},
) {
  const view = renderCapture(h, entries, opts);
  await signedIn();
  setNavigatorOnline(false);
  if (opts.goto) await goTo(opts.goto);
  return view;
}
