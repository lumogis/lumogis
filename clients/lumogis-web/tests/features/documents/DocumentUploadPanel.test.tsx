// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { type ReactNode } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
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

const jobMock = vi.hoisted(() => vi.fn());

vi.mock("../../../src/api/ingest", () => ({
  uploadIngestFile: (...args: unknown[]) => uploadMock(...args),
  getIngestBatch: (...args: unknown[]) => batchMock(...args),
  getIngestJob: jobMock,
}));

function job(over: Record<string, unknown> = {}) {
  return {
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
    ...over,
  };
}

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
    jobMock.mockReset();
    jobMock.mockResolvedValue(job());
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
  it.each([
    ["No text could be read, so it isn't in your Library", "No text could be read, so it isn't in your Library"],
    [null, "Done"],
  ])("ends a finished row with what Core says (%s)", async (statusMessage, shown) => {
    uploadMock.mockResolvedValue({ status: "queued", file_id: "a", job_id: 1 });
    jobMock.mockResolvedValue(
      job({ stage: "done", status: "done", progress_pct: 100, status_message: statusMessage }),
    );
    const user = userEvent.setup();
    render(wrapper(<DocumentUploadPanel client={{} as never} />));

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["x"], "scan.pdf", { type: "application/pdf" }));

    expect(await screen.findByText(shown)).toBeInTheDocument();
    if (statusMessage) expect(screen.queryByText("Done")).not.toBeInTheDocument();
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

describe("DocumentUploadPanel destination (LUM-893)", () => {
  beforeEach(() => {
    uploadMock.mockReset();
    uploadMock.mockResolvedValue({ status: "queued", file_id: "f1", job_id: 1 });
    batchMock.mockResolvedValue({ batch_id: "b", completed: 0, failed: 0, in_progress: 0 });
    limitsMock.mockResolvedValue(LIMITS);
    jobMock.mockResolvedValue(job());
  });

  // One client for every render, so only the destination can renew the upload callback.
  const client = {} as never;
  const panel = (destination: "personal" | "family") => (
    <DocumentUploadPanel
      client={client}
      familyWith={["Ben", "Cleo"]}
      destination={destination}
      onDestinationChange={() => {}}
    />
  );
  const drop = (name: string) =>
    userEvent.upload(screen.getByLabelText("Choose files to upload"), new File(["x"], name));
  const sent = () => uploadMock.mock.calls.map((c) => (c[2] as { destination?: string }).destination);

  it("says who will see a Family upload", () => {
    render(wrapper(panel("family")));
    expect(screen.getByText("Ben and Cleo will see it too once Lumogis has read it.")).toBeTruthy();
  });

  it("each batch takes the destination shown when its files were chosen", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ui = (d: "personal" | "family") => (
      <QueryClientProvider client={qc}>{panel(d)}</QueryClientProvider>
    );
    const view = render(ui("family"));
    await drop("a.txt");
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    await drop("b.txt");
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    view.rerender(ui("personal"));
    await drop("c.txt");
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(3));
    expect(sent()).toEqual(["family", "family", "personal"]);
  });

  it("locks the choice while files upload", async () => {
    let done: (v: unknown) => void = () => {};
    uploadMock.mockReturnValue(new Promise((resolve) => (done = resolve)));
    render(wrapper(panel("family")));
    await drop("a.txt");
    const choice = screen.getByTestId("upload-destination");
    for (const name of ["Only me", "Family"]) {
      expect(within(choice).getByRole("button", { name })).toBeDisabled();
    }
    done({ status: "queued", file_id: "f1", job_id: 1 });
    await waitFor(() =>
      expect(within(choice).getByRole("button", { name: "Only me" })).not.toBeDisabled(),
    );
  });

  it("keeps showing where the running batch goes when the tab changes", async () => {
    let done: (v: unknown) => void = () => {};
    uploadMock.mockReturnValue(new Promise((resolve) => (done = resolve)));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ui = (d: "personal" | "family") => (
      <QueryClientProvider client={qc}>{panel(d)}</QueryClientProvider>
    );
    const view = render(ui("family"));
    await drop("a.txt");
    view.rerender(ui("personal"));
    const pressed = () =>
      within(screen.getByTestId("upload-destination"))
        .getByRole("button", { name: "Family" })
        .getAttribute("aria-pressed");
    expect(pressed()).toBe("true");
    expect(screen.getByText(/will see it too/)).toBeTruthy();
    done({ status: "queued", file_id: "f1", job_id: 1 });
    await waitFor(() => expect(pressed()).toBe("false"));
  });

  it("says once that Family access is gone and asks for the shell again", async () => {
    const { ApiError } = await import("../../../src/api/client");
    uploadMock.mockRejectedValue(
      new ApiError(403, JSON.stringify({ detail: { error: "no_family_access" } })),
    );
    const reread = vi.fn();
    window.addEventListener("lumogis:shell-refresh", reread);
    render(wrapper(panel("family")));
    await userEvent.upload(screen.getByLabelText("Choose files to upload"), [
      new File(["x"], "a.txt"),
      new File(["y"], "b.txt"),
    ]);
    const sentence = "You can't save to Family. Ask an admin to turn it on.";
    expect((await screen.findByRole("alert")).textContent).toContain(sentence);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("alert").textContent!.split(sentence)).toHaveLength(2);
    expect(reread).toHaveBeenCalled();
    window.removeEventListener("lumogis:shell-refresh", reread);
  });

  it("looks at the Library again when the batch is done, also without a live message", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const refreshed = vi.spyOn(qc, "invalidateQueries");
    uploadMock.mockResolvedValue({ job_id: 1, file_id: "f1" });
    // As from the server before it has a job for the file.
    const batch = { batch_id: "b", completed: 0, failed: 0, in_progress: 0 };
    batchMock.mockResolvedValue(batch);
    render(
      <QueryClientProvider client={qc}>
        <DocumentUploadPanel client={{} as never} />
      </QueryClientProvider>,
    );
    await userEvent.upload(
      screen.getByLabelText("Choose files to upload"),
      new File(["x"], "a.txt", { type: "text/plain" }),
    );
    await waitFor(() => expect(refreshed).toHaveBeenCalled());
    refreshed.mockClear();
    batchMock.mockResolvedValue({ ...batch, completed: 1 });
    await waitFor(() => expect(refreshed).toHaveBeenCalledWith({ queryKey: ["documents"] }), {
      timeout: 3000,
    });
  });
});
