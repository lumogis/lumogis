// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { type ReactNode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import type { IngestLimits } from "../../../src/api/chatAttachments";
import { DocumentUploadPanel } from "../../../src/features/documents/DocumentUploadPanel";

const limitsMock = vi.hoisted(() => vi.fn());
vi.mock("../../../src/api/chatAttachments", async (orig) => ({
  ...(await orig<typeof import("../../../src/api/chatAttachments")>()),
  getIngestLimits: limitsMock,
}));

const LIMITS: IngestLimits = {
  max_file_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_image_pixels: 40_000_000,
  document_extensions: [".txt", ".pdf"],
  image_extensions: [".jpg", ".png"],
  image_mime_types: ["image/jpeg", "image/png"],
  ocr_enabled: true,
  max_attachments_per_message: 10,
  chat_ocr_max_pages: 20,
};

const uploadMock = vi.fn();
const batchMock = vi.fn();

vi.mock("../../../src/api/ingest", () => ({
  uploadIngestFile: (...args: unknown[]) => uploadMock(...args),
  getIngestBatch: (...args: unknown[]) => batchMock(...args),
  getIngestJob: vi.fn().mockResolvedValue({
    job_id: 1,
    stage: "queued",
    progress_pct: 0,
    status: "pending",
    file_id: "f1",
    batch_id: "b1",
    status_message: null,
    error: null,
    enqueued_at: null,
    started_at: null,
    finished_at: null,
  }),
}));

function wrapper(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("DocumentUploadPanel", () => {
  beforeEach(() => {
    uploadMock.mockReset();
    batchMock.mockReset();
    limitsMock.mockReset();
    limitsMock.mockResolvedValue(LIMITS);
    batchMock.mockResolvedValue({
      batch_id: "batch-1",
      completed: 0,
      failed: 0,
      in_progress: 2,
    });
  });

  it("uploads multiple files sequentially and shows batch counter", async () => {
    uploadMock
      .mockResolvedValueOnce({ status: "queued", file_id: "a", job_id: 1 })
      .mockResolvedValueOnce({ status: "queued", file_id: "b", job_id: 2 });

    const user = userEvent.setup();
    render(wrapper(<DocumentUploadPanel client={{} as never} />));

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const f1 = new File(["one"], "one.txt", { type: "text/plain" });
    const f2 = new File(["two"], "two.txt", { type: "text/plain" });
    await user.upload(input, [f1, f2]);

    await waitFor(() => {
      expect(uploadMock).toHaveBeenCalledTimes(2);
    });
    expect(screen.getByTestId("ingest-batch-counter").textContent).toMatch(/of 2/);
  });
  // W10 (LUM-1017): the picker offers what Core reads, from GET /ingest/limits.
  it("builds the file picker's accept from Core's limits, photos included while OCR is on", async () => {
    render(wrapper(<DocumentUploadPanel client={{} as never} />));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await waitFor(() => expect(input.getAttribute("accept")).toBe(".txt,.pdf,.jpg,.png,image/jpeg,image/png"));
  });

  it("leaves photos out of accept when Core's OCR is off", async () => {
    limitsMock.mockResolvedValue({ ...LIMITS, ocr_enabled: false });
    render(wrapper(<DocumentUploadPanel client={{} as never} />));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await waitFor(() => expect(input.getAttribute("accept")).toBe(".txt,.pdf"));
  });

  it("has no accept attribute while the limits load, or when they cannot be read", async () => {
    limitsMock.mockRejectedValue(new Error("down"));
    render(wrapper(<DocumentUploadPanel client={{} as never} />));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).not.toHaveAttribute("accept");
    await waitFor(() => expect(limitsMock).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(input).not.toHaveAttribute("accept");
  });
});
