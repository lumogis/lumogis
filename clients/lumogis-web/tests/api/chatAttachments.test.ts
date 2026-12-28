// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W12 — the plain sentence for each way an attach can fail, and the thin
// request helpers. Core's refusals are proved in pytest; this pins the copy.

import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../../src/api/client";
import {
  deleteChatAttachment,
  getChatAttachment,
  getIngestLimits,
  messageForAttachmentError,
  retryChatAttachment,
  uploadChatAttachment,
  type IngestLimits,
} from "../../src/api/chatAttachments";

const LIMITS: IngestLimits = {
  max_file_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_image_pixels: 40_000_000,
  document_extensions: [".pdf", ".txt"],
  image_extensions: [".jpg", ".jpeg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 10,
  chat_ocr_max_pages: 20,
};

/** Core answers `{"detail": {"error": code}}`; `ApiError.detail` is that body as JSON. */
function coded(status: number, code: string): ApiError {
  return new ApiError(status, JSON.stringify({ detail: { error: code } }));
}

describe("messageForAttachmentError (LUM-1017 W12)", () => {
  it("413 file_too_large names the limits from the server", () => {
    expect(messageForAttachmentError(coded(413, "file_too_large"), LIMITS)).toBe(
      "That file is too large to attach (limit 20 MB for photos, 200 MB for documents).",
    );
  });

  it("413 file_too_large without limits still says the file is too large", () => {
    expect(messageForAttachmentError(coded(413, "file_too_large"))).toBe("That file is too large to attach.");
  });

  it("413 image_too_large is about reading the photo", () => {
    expect(messageForAttachmentError(coded(413, "image_too_large"))).toBe("That photo is too large to read.");
  });

  it("415 unsupported_image says which photo types work", () => {
    expect(messageForAttachmentError(coded(415, "unsupported_image"))).toBe(
      "Lumogis can read JPEG, PNG and WebP photos. Take a screenshot or save it as JPEG and try again.",
    );
  });

  it("415 unsupported_type says the type cannot be read", () => {
    expect(messageForAttachmentError(coded(415, "unsupported_type"))).toBe("Lumogis can't read this type of file.");
  });

  it("429 says too many files are waiting", () => {
    expect(messageForAttachmentError(coded(429, "too_many_pending"))).toMatch(/too many files are waiting/i);
  });

  it("507 says the Lumogis computer is full", () => {
    expect(messageForAttachmentError(coded(507, "storage_full"))).toBe(
      "Couldn't save the file. There is no space left on the Lumogis computer.",
    );
  });

  it("reads the code from a plain-string detail and from a `code` field too", () => {
    expect(messageForAttachmentError(new ApiError(413, JSON.stringify({ detail: "image_too_large" })))).toBe(
      "That photo is too large to read.",
    );
    expect(messageForAttachmentError(new ApiError(415, "x", "unsupported_image"))).toMatch(/JPEG, PNG and WebP/);
  });

  it("falls back on the status when the code is unknown", () => {
    expect(messageForAttachmentError(new ApiError(413, "file exceeds maximum upload size"))).toBe(
      "That file is too large to attach.",
    );
    expect(messageForAttachmentError(new ApiError(415, "unsupported file extension: .exe"))).toBe(
      "Lumogis can't read this type of file.",
    );
  });

  it("a network failure says so, and anything else is the generic copy", () => {
    expect(messageForAttachmentError(new ApiError(0, "network"))).toMatch(/connection/i);
    expect(messageForAttachmentError(new ApiError(500, "boom"))).toBe("Couldn't attach that file.");
    expect(messageForAttachmentError(new Error("x"))).toBe("Couldn't attach that file.");
    expect(messageForAttachmentError("x")).toBe("Couldn't attach that file.");
  });
});

describe("chat attachment requests", () => {
  function res(status: number, body: unknown): Response {
    return new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }

  it("uploads the file as the multipart field `file` and returns the attachment", async () => {
    const client = {
      uploadWithProgress: vi.fn(async (_p: string, form: FormData) => {
        expect((form.get("file") as File).name).toBe("letter.txt");
        return res(202, { attachment_id: "a1", status: "reading" });
      }),
    };
    const onProgress = vi.fn();
    const out = await uploadChatAttachment(client as never, new File(["x"], "letter.txt"), { onProgress });
    expect(out.attachment_id).toBe("a1");
    expect(client.uploadWithProgress).toHaveBeenCalledWith(
      "/api/v1/chat/attachments",
      expect.any(FormData),
      expect.objectContaining({ onProgress }),
    );
  });

  it("a refused upload throws an ApiError carrying the status and body", async () => {
    const client = { uploadWithProgress: vi.fn(async () => res(413, { detail: { error: "file_too_large" } })) };
    const err = await uploadChatAttachment(client as never, new File(["x"], "a.txt")).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(413);
    expect(messageForAttachmentError(err)).toMatch(/too large/);
  });

  it("get, retry, delete and limits use the documented routes", async () => {
    const calls: string[] = [];
    const client = {
      getJson: vi.fn(async (p: string) => {
        calls.push(`GET ${p}`);
        return {};
      }),
      postJson: vi.fn(async (p: string) => {
        calls.push(`POST ${p}`);
        return {};
      }),
      delete: vi.fn(async (p: string) => {
        calls.push(`DELETE ${p}`);
      }),
    };
    await getChatAttachment(client as never, "a b");
    await retryChatAttachment(client as never, "a1");
    await deleteChatAttachment(client as never, "a1");
    await getIngestLimits(client as never);
    expect(calls).toEqual([
      "GET /api/v1/chat/attachments/a%20b",
      "POST /api/v1/chat/attachments/a1/retry",
      "DELETE /api/v1/chat/attachments/a1",
      "GET /api/v1/ingest/limits",
    ]);
  });
});

describe("messageForAttachmentError, a Library document (LUM-1030 W2)", () => {
  it("names each way attaching a Library document is refused", () => {
    expect(messageForAttachmentError(coded(404, "document_not_found"))).toBe("That document is no longer in your Library.");
    expect(messageForAttachmentError(coded(409, "document_not_indexed"))).toBe(
      "That document is still being read. Try again when it is ready.",
    );
    expect(messageForAttachmentError(coded(422, "duplicate_document"))).toBe("That document is already attached.");
  });
});

describe("attachLibraryDocument (LUM-1030)", () => {
  it("posts the document id to /library", async () => {
    const postJson = vi.fn().mockResolvedValue({ attachment_id: "lib1" });
    const { attachLibraryDocument } = await import("../../src/api/chatAttachments");
    await attachLibraryDocument({ postJson } as never, 5);
    expect(postJson).toHaveBeenCalledWith("/api/v1/chat/attachments/library", { document_id: 5 });
  });
});
