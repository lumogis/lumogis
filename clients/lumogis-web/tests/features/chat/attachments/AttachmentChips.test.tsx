// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W5 — the chips above the composer: what each phase says, and which buttons show.

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ChatAttachment } from "../../../../src/api/chatAttachments";
import { AttachmentChips } from "../../../../src/features/chat/attachments/AttachmentChips";
import type { AttachmentChip } from "../../../../src/features/chat/attachments/useChatAttachments";

function chip(over: Partial<AttachmentChip> = {}): AttachmentChip {
  return {
    localId: "l1",
    chatId: null,
    file: new File(["x"], "letter.jpg", { type: "image/jpeg" }),
    name: "letter.jpg",
    size: 2048,
    isImage: true,
    phase: "ready",
    pct: 100,
    retryable: false,
    ...over,
  };
}

function info(over: Partial<ChatAttachment> = {}): ChatAttachment {
  return {
    attachment_id: "a1",
    filename: "letter.jpg",
    kind: "image",
    mime_type: "image/jpeg",
    size_bytes: 2048,
    status: "ready",
    error: null,
    has_text: true,
    text_truncated: false,
    ocr_pages_skipped: 0,
    pages_read_limit: null,
    ...over,
  };
}

describe("AttachmentChips (LUM-1017 W5)", () => {
  it("renders nothing without chips", () => {
    const { container } = render(<AttachmentChips chips={[]} onRemove={() => {}} onRetry={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says what each phase is", () => {
    render(
      <AttachmentChips
        chips={[
          chip({ localId: "1", name: "up.jpg", phase: "uploading", pct: 40 }),
          chip({ localId: "2", name: "read.jpg", phase: "reading" }),
          chip({ localId: "3", name: "done.jpg", phase: "ready", info: info() }),
          chip({ localId: "4", name: "blank.jpg", phase: "ready", info: info({ has_text: false }) }),
          chip({ localId: "5", name: "bad.jpg", phase: "failed", error: "Couldn't read this file", retryable: true }),
        ]}
        onRemove={() => {}}
        onRetry={() => {}}
      />,
    );
    const item = (name: string): HTMLElement => screen.getByText(name).closest("li")!;
    expect(item("up.jpg")).toHaveTextContent("Uploading… 40%");
    expect(item("read.jpg")).toHaveTextContent("Reading…");
    expect(item("done.jpg")).toHaveTextContent("Ready");
    expect(item("done.jpg")).not.toHaveTextContent("no text found");
    expect(item("blank.jpg")).toHaveTextContent("Ready — no text found");
    expect(item("bad.jpg")).toHaveTextContent("Couldn't read this file");
  });

  it("shows upload progress as a progress bar", () => {
    render(<AttachmentChips chips={[chip({ phase: "uploading", pct: 40 })]} onRemove={() => {}} onRetry={() => {}} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "40");
  });

  it("every chip has a Remove button named for its file, which calls onRemove", async () => {
    const onRemove = vi.fn();
    render(<AttachmentChips chips={[chip({ localId: "l9" })]} onRemove={onRemove} onRetry={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Remove letter.jpg" }));
    expect(onRemove).toHaveBeenCalledWith("l9");
  });

  it("Retry shows only on a failed chip that can be retried", async () => {
    const onRetry = vi.fn();
    render(
      <AttachmentChips
        chips={[
          chip({ localId: "r", name: "again.pdf", phase: "failed", error: "Couldn't read this file", retryable: true }),
          chip({ localId: "n", name: "never.pdf", phase: "failed", error: "This file is no longer available", retryable: false }),
          chip({ localId: "o", name: "fine.pdf", phase: "ready" }),
        ]}
        onRemove={() => {}}
        onRetry={onRetry}
      />,
    );
    expect(screen.getAllByRole("button", { name: /^Retry / })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Retry again.pdf" }));
    expect(onRetry).toHaveBeenCalledWith("r");
  });

  it("says 'Read the first 20 pages' when only the first pages of a scan were read", () => {
    render(
      <AttachmentChips
        chips={[
          chip({
            name: "scan.pdf",
            isImage: false,
            phase: "ready",
            info: info({ kind: "document", ocr_pages_skipped: 12, pages_read_limit: 20 }),
          }),
        ]}
        onRemove={() => {}}
        onRetry={() => {}}
      />,
    );
    expect(screen.getByText("scan.pdf").closest("li")).toHaveTextContent("Read the first 20 pages");
  });

  it("an image chip shows its local thumbnail, never as a labelled image", () => {
    render(<AttachmentChips chips={[chip({ previewUrl: "blob:preview-0" })]} onRemove={() => {}} onRetry={() => {}} />);
    const li = screen.getByText("letter.jpg").closest("li")!;
    const img = li.querySelector("img")!;
    expect(img).toHaveAttribute("src", "blob:preview-0");
    expect(img).toHaveAttribute("alt", "");
    expect(within(li).getAllByRole("button")).toHaveLength(1);
  });

  // LUM-1030 W4: a Library chip has no file and no size.
  it("a ready Library chip renders no size text", () => {
    render(
      <AttachmentChips
        chips={[chip({ file: undefined, documentId: 5, size: 0, isImage: false, name: "Lease.pdf", info: info({ kind: "document", filename: "Lease.pdf", size_bytes: 0 }) })]}
        onRemove={() => {}}
        onRetry={() => {}}
      />,
    );
    const li = screen.getByTestId("attachment-chip");
    expect(li).toHaveTextContent("Lease.pdf");
    expect(li.querySelector(".sr-only")).toBeNull();
  });
});
