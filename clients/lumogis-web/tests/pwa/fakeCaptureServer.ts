// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A small in-memory server for the capture routes, used by the device-note, upload-protocol and
// note-engine tests (LUM-977 step 2b). It implements the shipped-plus-P10 rules:
//
//  * `POST /captures {client_id}` with no content replays (200) whatever the row holds now; a body
//    with content and a different identity answers 409 (pre-P10: an empty body replays only while
//    the row is still empty);
//  * attachment uploads replay by `client_attachment_id` (200), a new one answers 201;
//  * PATCH stores exactly what it receives (an explicit `null` is stored as `null`);
//  * every request is recorded (method, path, body keys, part type and size, in-flight overlap);
//  * failures are injected per call: a network `TypeError`, a status, or a hang that ends only when
//    the request's signal aborts; `hold` parks a matching request until the test releases it.

export interface FakeRequest {
  method: string;
  path: string;
  bodyKeys: string[];
  body: Record<string, unknown> | null;
  partType?: string;
  partSize?: number;
  partName?: string;
  clientAttachmentId?: string;
  /** The row's `client_id` when the path names a capture created through this server. */
  token: string | null;
}

export interface FakeNote {
  id: string;
  client_id: string;
  title: string | null;
  text: string | null;
  url: string | null;
  tags: string[] | null;
  in_chat: boolean;
  pinned: boolean;
  attachments: Array<{ id: string; client_attachment_id: string; mime: string; size: number; kind: "image" | "audio" }>;
}

export type Failure =
  | { type: "network" }
  | { type: "status"; status: number; body?: unknown }
  | { type: "hang" };

type Match = (req: FakeRequest) => boolean;

interface Hold {
  match: Match;
  reached: () => void;
  gate: Promise<void>;
}

export interface FakeCaptureServer {
  fetch: typeof fetch;
  notes: Map<string, FakeNote>;
  requests: FakeRequest[];
  /** Fail the next `count` requests that `match` (default: every request). */
  failNext(failure: Failure, count?: number, match?: Match): void;
  /** Park the next request that `match`; `reached` resolves when it arrives, `release` lets it go. */
  hold(match: Match): { reached: Promise<void>; release: () => void };
  /** The pre-P10 identity rule: a repeated `{client_id}` after any change answers 409. */
  preP10: boolean;
  /** The most requests for one capture id that were in flight at once. */
  maxOverlap: () => number;
  noteByClientId(clientId: string): FakeNote | undefined;
  /** Seed a note as if another client had created it. */
  seed(note: Partial<FakeNote> & { id: string; client_id?: string }): FakeNote;
  reset(): void;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function detailOf(n: FakeNote): Record<string, unknown> {
  return {
    id: n.id,
    title: n.title,
    text: n.text,
    url: n.url,
    tags: n.tags,
    in_chat: n.in_chat,
    pinned: n.pinned,
    recall_state: "current",
    attachments: n.attachments.map((a) => ({
      id: a.id,
      attachment_type: a.kind,
      mime_type: a.mime,
      size_bytes: a.size,
      created_at: "2026-12-08T00:00:00Z",
      processing_status: "stored",
    })),
    transcripts: [],
    updated_at: "2026-12-08T00:00:00Z",
    created_at: "2026-12-08T00:00:00Z",
  };
}

const ALLOWED_IMAGE = new Set(["image/jpeg", "image/png", "image/webp"]);
const ALLOWED_AUDIO = new Set(["audio/webm", "audio/mp4", "audio/mpeg", "audio/wav", "audio/ogg"]);

export function createFakeCaptureServer(): FakeCaptureServer {
  const notes = new Map<string, FakeNote>();
  const requests: FakeRequest[] = [];
  const failures: Array<{ failure: Failure; left: number; match: Match }> = [];
  const holds: Hold[] = [];
  const inFlight = new Map<string, number>();
  let maxOverlap = 0;
  let counter = 0;

  const nextId = (prefix: string): string => {
    counter += 1;
    return `${prefix}-${counter}`;
  };

  const handler = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://fake.test");
    const path = url.pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    const rec: FakeRequest = { method, path, bodyKeys: [], body: null, token: null };

    const body = init?.body;
    if (typeof body === "string") {
      try {
        const parsed = JSON.parse(body) as Record<string, unknown>;
        rec.body = parsed;
        rec.bodyKeys = Object.keys(parsed);
      } catch {
        /* not JSON */
      }
    } else if (body && typeof FormData !== "undefined" && body instanceof FormData) {
      const f = body.get("file");
      if (f && typeof f === "object") {
        const file = f as File;
        rec.partType = file.type;
        rec.partSize = file.size;
        rec.partName = file.name;
      }
      const cid = body.get("client_attachment_id");
      if (typeof cid === "string") rec.clientAttachmentId = cid;
      rec.bodyKeys = Array.from(body.keys());
    }
    requests.push(rec);

    const capMatch = /^\/api\/v1\/captures\/([^/]+)/.exec(path);
    const capId = capMatch ? decodeURIComponent(capMatch[1]!) : null;
    if (capId) {
      const n = (inFlight.get(capId) ?? 0) + 1;
      inFlight.set(capId, n);
      maxOverlap = Math.max(maxOverlap, n);
    }
    try {
      const hold = holds.find((h) => h.match(rec));
      if (hold) {
        holds.splice(holds.indexOf(hold), 1);
        hold.reached();
        await hold.gate;
      }
      const fi = failures.findIndex((f) => f.left > 0 && f.match(rec));
      if (fi >= 0) {
        const f = failures[fi]!;
        f.left -= 1;
        if (f.failure.type === "network") throw new TypeError("Failed to fetch");
        if (f.failure.type === "hang") {
          await new Promise<never>((_resolve, reject) => {
            const sig = init?.signal;
            const abort = (): void => reject(new DOMException("Aborted", "AbortError"));
            if (sig?.aborted) abort();
            else sig?.addEventListener("abort", abort, { once: true });
          });
        }
        if (f.failure.type === "status") return json(f.failure.status, f.failure.body ?? { detail: "injected" });
      }
      return route(rec, path, method, init);
    } finally {
      if (capId) inFlight.set(capId, (inFlight.get(capId) ?? 1) - 1);
    }
  };

  const route = (rec: FakeRequest, path: string, method: string, init?: RequestInit): Response => {
    if (path === "/api/v1/captures" && method === "POST") {
      const b = rec.body ?? {};
      const clientId = String(b.client_id ?? "");
      const existing = Array.from(notes.values()).find((n) => n.client_id === clientId);
      const contentKeys = Object.keys(b).filter((k) => k !== "client_id");
      if (existing) {
        const rowEmpty =
          !existing.title && !existing.text && !existing.url && !existing.tags && existing.attachments.length === 0;
        if (contentKeys.length === 0) {
          if (this_preP10() && !rowEmpty) {
            return json(409, { detail: { error: "idempotency_key_conflict" } });
          }
          return json(200, { capture_id: existing.id, status: "pending" });
        }
        const same =
          (b.title ?? null) === existing.title && (b.text ?? null) === existing.text && (b.url ?? null) === existing.url;
        if (same) return json(200, { capture_id: existing.id, status: "pending" });
        return json(409, { detail: { error: "idempotency_key_conflict" } });
      }
      const n: FakeNote = {
        id: nextId("srv"),
        client_id: clientId,
        title: (b.title as string | null | undefined) ?? null,
        text: (b.text as string | null | undefined) ?? null,
        url: (b.url as string | null | undefined) ?? null,
        tags: (b.tags as string[] | null | undefined) ?? null,
        in_chat: true,
        pinned: false,
        attachments: [],
      };
      notes.set(n.id, n);
      return json(201, { capture_id: n.id, status: "pending" });
    }

    const m = /^\/api\/v1\/captures\/([^/]+)(?:\/attachments(?:\/([^/]+))?)?$/.exec(path);
    if (!m) return json(404, { detail: "unexpected" });
    const id = decodeURIComponent(m[1]!);
    const attId = m[2] ? decodeURIComponent(m[2]) : null;
    const isAttachments = path.includes("/attachments");
    const note = notes.get(id);
    rec.token = note?.client_id ?? null;
    if (!note) return json(404, { detail: { error: "capture_not_found" } });

    if (!isAttachments) {
      if (method === "GET") return json(200, detailOf(note));
      if (method === "PATCH") {
        const b = rec.body ?? {};
        if ("title" in b) note.title = b.title as string | null;
        if ("text" in b) note.text = b.text as string | null;
        if ("url" in b) note.url = b.url as string | null;
        if ("tags" in b) note.tags = b.tags as string[] | null;
        if ("in_chat" in b && typeof b.in_chat === "boolean") note.in_chat = b.in_chat;
        if ("pinned" in b && typeof b.pinned === "boolean") note.pinned = b.pinned;
        return json(200, detailOf(note));
      }
      if (method === "DELETE") {
        notes.delete(id);
        return new Response(null, { status: 204 });
      }
      return json(405, { detail: "method" });
    }

    if (method === "POST" && !attId) {
      const cid = rec.clientAttachmentId ?? "";
      const dup = note.attachments.find((a) => a.client_attachment_id === cid);
      if (dup) return json(200, attSummary(dup));
      const mime = (rec.partType ?? "").split(";")[0]!;
      const kind = ALLOWED_IMAGE.has(mime) ? "image" : ALLOWED_AUDIO.has(mime) ? "audio" : null;
      if (!kind) return json(415, { detail: { error: "mime_type_not_allowed" } });
      const a = { id: nextId("att"), client_attachment_id: cid, mime, size: rec.partSize ?? 0, kind } as const;
      note.attachments.push({ ...a });
      void init;
      return json(201, attSummary(a));
    }
    if (method === "DELETE" && attId) {
      const before = note.attachments.length;
      note.attachments = note.attachments.filter((a) => a.id !== attId);
      if (note.attachments.length === before) return json(404, { detail: { error: "attachment_not_found" } });
      return new Response(null, { status: 204 });
    }
    return json(404, { detail: "unexpected" });
  };

  function attSummary(a: { id: string; mime: string; size: number; kind: string }): Record<string, unknown> {
    return {
      id: a.id,
      attachment_type: a.kind,
      mime_type: a.mime,
      size_bytes: a.size,
      created_at: "2026-12-08T00:00:00Z",
      processing_status: "stored",
    };
  }

  const server: FakeCaptureServer = {
    fetch: handler as typeof fetch,
    notes,
    requests,
    preP10: false,
    failNext(failure, count = 1, match = () => true) {
      failures.push({ failure, left: count, match });
    },
    hold(match) {
      let reached!: () => void;
      let release!: () => void;
      const reachedP = new Promise<void>((r) => {
        reached = r;
      });
      const gate = new Promise<void>((r) => {
        release = r;
      });
      holds.push({ match, reached, gate });
      return { reached: reachedP, release };
    },
    maxOverlap: () => maxOverlap,
    noteByClientId: (cid) => Array.from(notes.values()).find((n) => n.client_id === cid),
    seed(n) {
      const full: FakeNote = {
        client_id: n.client_id ?? `seed-${n.id}`,
        title: null,
        text: null,
        url: null,
        tags: null,
        in_chat: true,
        pinned: false,
        attachments: [],
        ...n,
      };
      notes.set(full.id, full);
      return full;
    },
    reset() {
      notes.clear();
      requests.length = 0;
      failures.length = 0;
      holds.length = 0;
      inFlight.forEach((_v, k) => inFlight.delete(k));
      maxOverlap = 0;
    },
  };

  function this_preP10(): boolean {
    return server.preP10;
  }

  return server;
}
