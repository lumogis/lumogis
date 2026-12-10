// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi } from "vitest";

import {
  answerOlderNotes,
  deleteCaptureAttachment,
  fetchCaptureAttachmentBlob,
  formatCaptureErrorMessage,
  getCapture,
  getOlderNotes,
  listCaptures,
} from "../../src/api/captures";
import { ApiClient, ApiError } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";

function jsonRes(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function clientWith(fetchImpl: (url: string, init?: RequestInit) => Promise<Response>): ApiClient {
  const tokens = new AccessTokenStore();
  tokens.set("tok");
  return new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
}

describe("older notes, attachment delete and blob fetch (LUM-977 step 2b)", () => {
  it("A1 getOlderNotes GETs /api/v1/captures/older-notes and returns {count}", async () => {
    const f = vi.fn(async () => jsonRes(200, { count: 3 }));
    expect(await getOlderNotes(clientWith(f))).toEqual({ count: 3 });
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/captures/older-notes");
    expect(init.method).toBe("GET");
  });

  it("A2 answerOlderNotes(client, true) POSTs {use_in_chat: true}", async () => {
    const f = vi.fn(async () => jsonRes(200, { count: 3 }));
    await answerOlderNotes(clientWith(f), true);
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/captures/older-notes");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ use_in_chat: true });
  });

  it("A3 deleteCaptureAttachment DELETEs the attachment, ids URI-encoded", async () => {
    const f = vi.fn(async () => new Response(null, { status: 204 }));
    await deleteCaptureAttachment(clientWith(f), "cap/1", "att 2");
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/captures/cap%2F1/attachments/att%202");
    expect(init.method).toBe("DELETE");
  });

  it("A4 fetchCaptureAttachmentBlob refreshes a 401 once, replays, and returns the Blob", async () => {
    const seen: string[] = [];
    const f = vi.fn(async (url: string, init?: RequestInit) => {
      const auth = new Headers(init?.headers).get("Authorization");
      seen.push(`${url} ${auth}`);
      if (url.includes("/auth/refresh")) return jsonRes(200, { access_token: "fresh" });
      if (auth === "Bearer tok") return jsonRes(401, { detail: "expired" });
      return new Response(new TextEncoder().encode("png-bytes"), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      });
    });
    const blob = await fetchCaptureAttachmentBlob(clientWith(f), "c1", "a1");
    expect(blob.size).toBe("png-bytes".length);
    expect(seen.filter((s) => s.startsWith("/api/v1/captures/c1/attachments/a1"))).toEqual([
      "/api/v1/captures/c1/attachments/a1 Bearer tok",
      "/api/v1/captures/c1/attachments/a1 Bearer fresh",
    ]);
  });

  it("A4 fetchCaptureAttachmentBlob rejects a 404 with ApiError(404)", async () => {
    const f = vi.fn(async () => jsonRes(404, { detail: { error: "attachment_not_found" } }));
    await expect(fetchCaptureAttachmentBlob(clientWith(f), "c1", "a1")).rejects.toMatchObject({
      status: 404,
    });
    await expect(fetchCaptureAttachmentBlob(clientWith(f), "c1", "a1")).rejects.toBeInstanceOf(
      ApiError,
    );
  });

  it("A7 getCapture passes the signal; an aborted signal rejects without a retry", async () => {
    const f = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.signal?.aborted) throw new DOMException("aborted", "AbortError");
      return jsonRes(200, { id: "c1" });
    });
    const ctl = new AbortController();
    await getCapture(clientWith(f), "c1", { signal: ctl.signal });
    expect((f.mock.calls[0] as unknown as [string, RequestInit])[1].signal).toBe(ctl.signal);

    ctl.abort();
    await expect(getCapture(clientWith(f), "c1", { signal: ctl.signal })).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(f).toHaveBeenCalledTimes(2);
  });
});

describe("the notes list (LUM-977 step 2b)", () => {
  it("A6 listCaptures pages by limit and offset and sends no status parameter", async () => {
    const urls: string[] = [];
    const client = clientWith(async (url) => {
      urls.push(String(url));
      return jsonRes(200, { captures: [], total: 0, limit: 30, offset: 30 });
    });
    await listCaptures(client, { limit: 30, offset: 30 });
    await listCaptures(client);
    expect(urls).toHaveLength(2);
    expect(urls[0]).toContain("limit=30");
    expect(urls[0]).toContain("offset=30");
    for (const u of urls) expect(u).not.toContain("status");
    expect(urls[1]!.endsWith("/api/v1/captures")).toBe(true);
  });

  it("the retired index route has no client call", async () => {
    const api = await import("../../src/api/captures");
    expect(["index", "Capture"].join("") in api).toBe(false);
  });
});

describe("formatCaptureErrorMessage — note copy (LUM-977 step 2b)", () => {
  it("A5 a refused delete says nothing was removed", () => {
    expect(formatCaptureErrorMessage(503, '{"detail":{"error":"note_delete_unavailable"}}')).toBe(
      "Couldn't delete this note just now. Nothing was removed. Try again in a minute.",
    );
  });

  it("A5 an idempotency conflict says the note may already be on the server", () => {
    expect(formatCaptureErrorMessage(409, '{"detail":{"error":"idempotency_key_conflict"}}')).toBe(
      "This note may already be on your server. Check your notes, then discard this copy.",
    );
  });
});

const body = (code: string) => JSON.stringify({ detail: { code, message: "server words" } });

describe("formatCaptureErrorMessage — speech-to-text codes (LUM-995)", () => {
  it("says the model is still downloading and that the audio is saved", () => {
    expect(formatCaptureErrorMessage(503, body("stt_model_missing"))).toBe(
      "The speech model is still downloading. Your audio is saved; transcribe it again in a minute.",
    );
  });

  it("says the engine isn't answering yet and that the audio is saved", () => {
    expect(formatCaptureErrorMessage(503, body("stt_unreachable"))).toBe(
      "The speech engine isn't answering yet. Your audio is saved; transcribe it again in a few minutes.",
    );
  });

  it("keeps the existing copy for the two older codes", () => {
    const old =
      "Transcription is unavailable on the server. Your audio is still saved as an attachment if upload succeeded.";
    expect(formatCaptureErrorMessage(503, body("stt_disabled"))).toBe(old);
    expect(formatCaptureErrorMessage(503, body("stt_processing_error"))).toBe(old);
  });
});
