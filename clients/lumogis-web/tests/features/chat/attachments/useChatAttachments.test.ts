// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W4 — the composer's chip state machine: uploading, reading, ready, failed.
// Core's reading and its limits are proved in pytest; this pins what the member sees and
// which requests the page makes.

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../../../src/api/client";
import type { ChatAttachment, IngestLimits } from "../../../../src/api/chatAttachments";
import { useChatAttachments } from "../../../../src/features/chat/attachments/useChatAttachments";

const api = vi.hoisted(() => ({
  uploadChatAttachment: vi.fn(),
  getChatAttachment: vi.fn(),
  deleteChatAttachment: vi.fn(),
  retryChatAttachment: vi.fn(),
  attachLibraryDocument: vi.fn(),
}));
vi.mock("../../../../src/api/chatAttachments", async (orig) => ({
  ...(await orig<typeof import("../../../../src/api/chatAttachments")>()),
  ...api,
}));

const LIMITS: IngestLimits = {
  max_file_bytes: 1000,
  max_image_bytes: 100,
  max_image_pixels: 40_000_000,
  document_extensions: [".pdf", ".txt"],
  image_extensions: [".jpg", ".jpeg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 3,
  chat_ocr_max_pages: 20,
};

function attachment(over: Partial<ChatAttachment> = {}): ChatAttachment {
  return {
    attachment_id: "a1",
    filename: "letter.txt",
    kind: "document",
    mime_type: "text/plain",
    size_bytes: 10,
    status: "reading",
    error: null,
    has_text: false,
    text_truncated: false,
    ocr_pages_skipped: 0,
    pages_read_limit: null,
    ...over,
  };
}

const file = (name: string, type = "text/plain", size = 10): File => {
  const f = new File(["x"], name, { type });
  Object.defineProperty(f, "size", { value: size });
  return f;
};

const client = {} as never;

/** Let resolved promises and the timers they scheduled run. */
async function settle(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

let created: string[];
let revoked: string[];
beforeEach(() => {
  vi.useFakeTimers();
  Object.values(api).forEach((m) => m.mockReset());
  api.deleteChatAttachment.mockResolvedValue(undefined);
  created = [];
  revoked = [];
  vi.stubGlobal("URL", Object.assign(URL, {
    createObjectURL: vi.fn(() => {
      const u = `blob:preview-${created.length}`;
      created.push(u);
      return u;
    }),
    revokeObjectURL: vi.fn((u: string) => {
      revoked.push(u);
    }),
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useChatAttachments (LUM-1017 W4)", () => {
  it("a file goes uploading (with percent) -> reading -> ready", async () => {
    api.uploadChatAttachment.mockImplementation(async (_c, _f, opts) => {
      opts.onProgress(50, 100);
      await new Promise((r) => setTimeout(r, 100));
      return attachment({ status: "reading" });
    });
    api.getChatAttachment.mockResolvedValue(attachment({ status: "ready", has_text: true }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));

    act(() => result.current.add([file("letter.txt")]));
    expect(result.current.chips[0]).toMatchObject({ name: "letter.txt", phase: "uploading", pct: 50 });
    expect(result.current.pending()).toEqual(["letter.txt"]);

    await settle(100);
    expect(result.current.chips[0]).toMatchObject({ phase: "reading", attachmentId: "a1" });
    expect(result.current.readyIds()).toEqual([]);

    await settle(1000); // the poll
    expect(result.current.chips[0]).toMatchObject({ phase: "ready" });
    expect(result.current.chips[0]!.info?.has_text).toBe(true);
    expect(result.current.readyIds()).toEqual(["a1"]);
    expect(result.current.pending()).toEqual([]);
  });

  it("polls every second for 10 seconds, then every 3 seconds, and stops at ready", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);

    await settle(10_000);
    const early = api.getChatAttachment.mock.calls.length;
    expect(early).toBeGreaterThanOrEqual(9);
    expect(early).toBeLessThanOrEqual(11);
    await settle(9_000);
    const later = api.getChatAttachment.mock.calls.length - early;
    expect(later).toBeGreaterThanOrEqual(2);
    expect(later).toBeLessThanOrEqual(4);

    api.getChatAttachment.mockResolvedValue(attachment({ status: "ready" }));
    await settle(3_000);
    const atReady = api.getChatAttachment.mock.calls.length;
    await settle(30_000);
    expect(api.getChatAttachment.mock.calls.length).toBe(atReady); // no more polls
  });

  it("one timer polls every reading chip", async () => {
    api.uploadChatAttachment
      .mockResolvedValueOnce(attachment({ attachment_id: "a1" }))
      .mockResolvedValueOnce(attachment({ attachment_id: "a2", filename: "b.txt" }));
    api.getChatAttachment.mockImplementation(async (_c, id: string) => attachment({ attachment_id: id, status: "ready" }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt"), file("b.txt")]));
    await settle(0);
    await settle(1000);
    expect(result.current.readyIds()).toEqual(["a1", "a2"]);
  });

  it("a read that fails shows its reason and a Retry that asks Core to read it again", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment({ status: "failed", error: "extract_failed" }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);
    await settle(1000);

    expect(result.current.chips[0]).toMatchObject({ phase: "failed", error: "Couldn't read this file", retryable: true });
    expect(result.current.failed()).toEqual(["letter.txt"]);

    api.retryChatAttachment.mockResolvedValue(attachment({ status: "reading" }));
    api.getChatAttachment.mockResolvedValue(attachment({ status: "ready" }));
    act(() => result.current.retry(result.current.chips[0]!.localId));
    await settle(0);
    expect(api.retryChatAttachment).toHaveBeenCalledWith(client, "a1");
    expect(result.current.chips[0]!.phase).toBe("reading");
    await settle(1000);
    await settle(0);
    expect(result.current.chips[0]!.phase).toBe("ready");
  });

  it("a file that is gone (storage_missing) cannot be retried", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment());
    api.getChatAttachment.mockResolvedValue(attachment({ status: "failed", error: "storage_missing" }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);
    await settle(1000);
    expect(result.current.chips[0]).toMatchObject({ phase: "failed", retryable: false, error: "This file is no longer available" });
  });

  it("refuses a file over the count as a failed chip, with no request", async () => {
    api.uploadChatAttachment.mockImplementation(async () => attachment());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS)); // cap is 3
    act(() => result.current.add([file("a.txt"), file("b.txt"), file("c.txt")]));
    await settle(0);
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(3);

    api.uploadChatAttachment.mockClear();
    act(() => result.current.add([file("d.txt")]));
    await settle(0);
    expect(api.uploadChatAttachment).not.toHaveBeenCalled();
    expect(result.current.chips[3]).toMatchObject({ phase: "failed", retryable: false });
    expect(result.current.chips[3]!.error).toBe("You can attach up to 3 files to a message.");
    // A refused chip does not use up a place.
    act(() => result.current.remove(result.current.chips[0]!.localId));
    act(() => result.current.add([file("e.txt")]));
    await settle(0);
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(1);
  });

  it("refuses a wrong type and an oversize file as failed chips, with no request", async () => {
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("virus.exe", "application/octet-stream"), file("big.pdf", "application/pdf", 5000)]));
    await settle(0);
    expect(api.uploadChatAttachment).not.toHaveBeenCalled();
    expect(result.current.chips.map((c) => c.phase)).toEqual(["failed", "failed"]);
    expect(result.current.chips.map((c) => c.retryable)).toEqual([false, false]);
    expect(result.current.chips[0]!.error).toBe("Lumogis can't read this type of file.");
    expect(result.current.chips[1]!.error).toBe("That file is too large to attach (limit 100 B for photos, 1000 B for documents).");
    expect(result.current.failed()).toEqual(["virus.exe", "big.pdf"]);
  });

  it("a photo over the photo limit is refused even when it is under the document limit", async () => {
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("photo.jpg", "image/jpeg", 500)]));
    await settle(0);
    expect(api.uploadChatAttachment).not.toHaveBeenCalled();
    expect(result.current.chips[0]!.phase).toBe("failed");
  });

  it("an image the picker names by type only (a .heic) is left to Core's check", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment({ kind: "image" }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("IMG_1.heic", "image/heic", 50)]));
    await settle(0);
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(1);
  });

  it("an upload Core refuses is a failed chip with Core's sentence", async () => {
    api.uploadChatAttachment.mockRejectedValue(new ApiError(415, JSON.stringify({ detail: { error: "unsupported_image" } })));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("shot.png", "image/png")]));
    await settle(0);
    expect(result.current.chips[0]).toMatchObject({
      phase: "failed",
      retryable: false,
      error: "Lumogis can read JPEG, PNG and WebP photos. Take a screenshot or save it as JPEG and try again.",
    });
  });

  it("a network failure during upload can be retried by uploading again", async () => {
    api.uploadChatAttachment.mockRejectedValueOnce(new ApiError(0, "network"));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);
    expect(result.current.chips[0]).toMatchObject({ phase: "failed", retryable: true });

    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "ready" }));
    act(() => result.current.retry(result.current.chips[0]!.localId));
    await settle(0);
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(2);
    expect(result.current.chips[0]!.phase).toBe("ready");
  });

  it("removing a chip during upload aborts it, and never calls DELETE", async () => {
    let signal!: AbortSignal;
    api.uploadChatAttachment.mockImplementation(
      (_c, _f, opts) =>
        new Promise((_res, rej) => {
          signal = opts.signal;
          opts.signal.addEventListener("abort", () => rej(new DOMException("aborted", "AbortError")));
        }),
    );
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);
    act(() => result.current.remove(result.current.chips[0]!.localId));
    await settle(0);

    expect(signal.aborted).toBe(true);
    expect(result.current.chips).toEqual([]);
    expect(api.deleteChatAttachment).not.toHaveBeenCalled();
  });

  it("removing an uploaded chip deletes it on Core, and a refusal (409) is ignored", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "ready" }));
    api.deleteChatAttachment.mockRejectedValue(new ApiError(409, "attachment_sent"));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);
    act(() => result.current.remove(result.current.chips[0]!.localId));
    await settle(0);

    expect(api.deleteChatAttachment).toHaveBeenCalledWith(client, "a1");
    expect(result.current.chips).toEqual([]);
  });

  it("an image gets a local preview that is revoked on remove and on unmount; sending keeps the server rows", async () => {
    api.uploadChatAttachment.mockImplementation(async (_c, f: File) =>
      attachment({ attachment_id: f.name, kind: "image", status: "ready" }),
    );
    const { result, unmount } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("one.png", "image/png"), file("two.png", "image/png"), file("c.txt")]));
    await settle(0);
    expect(result.current.chips.map((c) => c.previewUrl)).toEqual(["blob:preview-0", "blob:preview-1", undefined]);

    act(() => result.current.remove(result.current.chips[0]!.localId));
    expect(revoked).toEqual(["blob:preview-0"]);

    unmount();
    expect(revoked).toContain("blob:preview-1");
  });

  it("clearAfterSend empties the chips without deleting on Core; restore puts them back", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment({ status: "ready" }));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("letter.txt")]));
    await settle(0);

    let held!: ReturnType<typeof result.current.clearAfterSend>;
    act(() => {
      held = result.current.clearAfterSend();
    });
    expect(result.current.chips).toEqual([]);
    expect(held).toHaveLength(1);
    expect(api.deleteChatAttachment).not.toHaveBeenCalled();

    act(() => result.current.restore(held));
    expect(result.current.readyIds()).toEqual(["a1"]);
  });

  it("unmount aborts uploads in flight and stops polling", async () => {
    let signal!: AbortSignal;
    api.uploadChatAttachment.mockImplementationOnce((_c, _f, opts) => {
      signal = opts.signal;
      return new Promise(() => undefined);
    });
    api.uploadChatAttachment.mockResolvedValueOnce(attachment({ attachment_id: "a2" }));
    api.getChatAttachment.mockResolvedValue(attachment({ attachment_id: "a2" }));
    const { result, unmount } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.add([file("slow.txt"), file("b.txt")]));
    await settle(1000);
    const polls = api.getChatAttachment.mock.calls.length;
    unmount();
    expect(signal.aborted).toBe(true);
    await settle(10_000);
    expect(api.getChatAttachment.mock.calls.length).toBe(polls);
  });
});

describe("useChatAttachments, a Library document (LUM-1030 W1)", () => {
  const libraryInfo = (over: Partial<ChatAttachment> = {}): ChatAttachment =>
    attachment({ attachment_id: "lib1", filename: "Lease.pdf", status: "ready", has_text: true, size_bytes: 0, source: "library", ...over });

  it("posts the document once, ends up ready with the returned name, and is sent as a Library chip", async () => {
    api.attachLibraryDocument.mockResolvedValue(libraryInfo());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));

    act(() => result.current.addLibrary(5));
    expect(result.current.chips[0]).toMatchObject({ documentId: 5, phase: "uploading" });
    await settle(0);

    expect(api.attachLibraryDocument).toHaveBeenCalledTimes(1);
    expect(api.attachLibraryDocument.mock.calls[0]![1]).toBe(5);
    expect(result.current.chips[0]).toMatchObject({ phase: "ready", name: "Lease.pdf", attachmentId: "lib1" });
    expect(result.current.chips[0]!.file).toBeUndefined();
    expect(result.current.readyIds()).toEqual(["lib1"]);
    expect(result.current.readyAttachments()[0]).toMatchObject({
      attachment_id: "lib1",
      source: "library",
      document_id: 5,
      library: "kept",
    });
    // No file to upload or poll: nothing was uploaded and nothing is polled.
    await settle(5000);
    expect(api.uploadChatAttachment).not.toHaveBeenCalled();
    expect(api.getChatAttachment).not.toHaveBeenCalled();
  });

  it("a second add of the same document is a no-op", async () => {
    api.attachLibraryDocument.mockResolvedValue(libraryInfo());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.addLibrary(5));
    act(() => result.current.addLibrary(5));
    await settle(0);
    expect(result.current.chips).toHaveLength(1);
    expect(api.attachLibraryDocument).toHaveBeenCalledTimes(1);
  });

  it("at the cap the chip is refused, with the up-to-N-files copy, and nothing is posted", async () => {
    api.uploadChatAttachment.mockResolvedValue(attachment());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS)); // max 3
    act(() => result.current.add([file("a.txt"), file("b.txt"), file("c.txt")]));
    await settle(0);
    act(() => result.current.addLibrary(9));
    expect(result.current.chips[3]).toMatchObject({
      phase: "failed",
      refused: true,
      error: "You can attach up to 3 files to a message.",
    });
    expect(api.attachLibraryDocument).not.toHaveBeenCalled();
  });

  it("a document that is gone fails the chip and a Retry could not help", async () => {
    api.attachLibraryDocument.mockRejectedValue(new ApiError(404, JSON.stringify({ detail: { error: "document_not_found" } })));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.addLibrary(5));
    await settle(0);
    expect(result.current.chips[0]).toMatchObject({
      phase: "failed",
      error: "That document is no longer in your Library.",
      retryable: false,
    });
  });

  // VERIFY-PLAN: LUM-1030 W1 — the other refusals a Retry could never fix.
  it.each([
    ["duplicate_document", 422],
    ["too_many_pending", 429],
  ])("%s (%i) fails the chip with no Retry", async (code, status) => {
    api.attachLibraryDocument.mockRejectedValue(new ApiError(status, JSON.stringify({ detail: { error: code } })));
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.addLibrary(5));
    await settle(0);
    expect(result.current.chips[0]).toMatchObject({ phase: "failed", retryable: false });
  });

  it.each([
    ["document_not_indexed", 409],
    ["server_error", 503],
  ])("%s fails the chip with a Retry that posts again once", async (code, status) => {
    api.attachLibraryDocument
      .mockRejectedValueOnce(new ApiError(status, JSON.stringify({ detail: { error: code } })))
      .mockResolvedValueOnce(libraryInfo());
    const { result } = renderHook(() => useChatAttachments(client, LIMITS));
    act(() => result.current.addLibrary(5));
    await settle(0);
    expect(result.current.chips[0]).toMatchObject({ phase: "failed", retryable: true });

    act(() => result.current.retry(result.current.chips[0]!.localId));
    await settle(0);
    expect(api.attachLibraryDocument).toHaveBeenCalledTimes(2);
    expect(result.current.chips[0]).toMatchObject({ phase: "ready", attachmentId: "lib1" });
  });
});

describe("useChatAttachments, files in two chats (LUM-1191)", () => {
  const mount = () =>
    renderHook(({ chat }: { chat: string | null }) => useChatAttachments(client, LIMITS, chat), {
      initialProps: { chat: "one" as string | null },
    });

  beforeEach(() => {
    let n = 0;
    api.uploadChatAttachment.mockImplementation(async () => attachment({ attachment_id: `a${(n += 1)}`, status: "ready" }));
  });

  it("clearAfterSend takes the open chat's files only", async () => {
    const { result, rerender } = mount();
    act(() => result.current.add([file("one.txt")]));
    rerender({ chat: "two" });
    act(() => result.current.add([file("two.txt")]));
    await settle();

    let held: string[] = [];
    act(() => {
      held = result.current.clearAfterSend().map((c) => c.name);
    });

    expect(held).toEqual(["two.txt"]);
    rerender({ chat: "one" });
    expect(result.current.chips.map((c) => c.name)).toEqual(["one.txt"]);
  });

  it("the limit counts each chat's files by itself", async () => {
    const { result, rerender } = mount();
    act(() => result.current.add([file("a.txt"), file("b.txt"), file("c.txt")]));
    rerender({ chat: "two" });
    act(() => result.current.add([file("d.txt")]));
    await settle();

    expect(result.current.failed()).toEqual([]);
    expect(api.uploadChatAttachment).toHaveBeenCalledTimes(4);
  });

  it("a Library document attached in one chat can be attached in another, once in each", async () => {
    api.attachLibraryDocument.mockResolvedValue(attachment({ status: "ready" }));
    const { result, rerender } = mount();
    act(() => result.current.addLibrary(7));
    act(() => result.current.addLibrary(7));
    rerender({ chat: "two" });
    act(() => result.current.addLibrary(7));
    await settle();

    expect(result.current.chips).toHaveLength(1);
    expect(api.attachLibraryDocument).toHaveBeenCalledTimes(2);
  });
});
