// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-582 Rung 1 — ShareConversation: editable summary share, snapshot notice,
// non-owner read-only, can_share disable, edit-preservation prefill.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiError } from "../../../src/api/client";
import { ShareConversation } from "../../../src/features/chat/ShareConversation";

const getConversation = vi.fn();
const publishConversation = vi.fn();
const unpublishConversation = vi.fn();
const requestChatSummary = vi.fn();

vi.mock("../../../src/api/conversations", async () => {
  const actual = await vi.importActual<typeof import("../../../src/api/conversations")>(
    "../../../src/api/conversations",
  );
  return {
    ...actual,
    getConversation: (...a: unknown[]) => getConversation(...a),
    publishConversation: (...a: unknown[]) => publishConversation(...a),
    unpublishConversation: (...a: unknown[]) => unpublishConversation(...a),
    requestChatSummary: (...a: unknown[]) => requestChatSummary(...a),
  };
});

const CLIENT = {} as never;

function detail(over: Record<string, unknown> = {}) {
  return {
    conversation_id: "c1",
    title: "Trip planning",
    summary: "AI summary of the trip",
    topics: [],
    entities: [],
    ended_at: "2026-06-01T00:00:00Z",
    scope: "personal",
    messages: [],
    share_status: "personal",
    is_owner: true,
    can_share: true,
    shared_summary: null,
    ...over,
  };
}

function renderShare() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ShareConversation client={CLIENT} conversationId="c1" />
    </QueryClientProvider>,
  );
}

describe("ShareConversation", () => {
  beforeEach(() => {
    getConversation.mockReset();
    publishConversation.mockReset().mockResolvedValue({});
    unpublishConversation.mockReset().mockResolvedValue(undefined);
    requestChatSummary.mockReset().mockResolvedValue({ status: "queued" });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("owner shares a personal conversation with an edited summary + snapshot notice", async () => {
    getConversation.mockResolvedValue(detail());
    const ev = userEvent.setup();
    renderShare();

    await ev.click(await screen.findByTestId("conversation-share-start"));
    const box = screen.getByTestId("conversation-share-summary");
    expect(box).toHaveValue("AI summary of the trip"); // prefilled from AI summary
    expect(screen.getByTestId("conversation-snapshot-notice")).toHaveTextContent(
      /new messages won.t be shared automatically/i,
    );

    await ev.clear(box);
    await ev.type(box, "Corrected household summary");
    await ev.click(screen.getByTestId("conversation-share-confirm"));

    await waitFor(() => expect(publishConversation).toHaveBeenCalledTimes(1));
    expect(publishConversation).toHaveBeenCalledWith(CLIENT, "c1", {
      shared_summary: "Corrected household summary",
    });
  });

  it("prefills the editor from the current shared_summary (preserves prior edit)", async () => {
    getConversation.mockResolvedValue(
      detail({ share_status: "shared", shared_summary: "Prior edit" }),
    );
    const ev = userEvent.setup();
    renderShare();

    expect(await screen.findByTestId("conversation-shared-badge")).toBeInTheDocument();
    await ev.click(screen.getByRole("button", { name: /edit summary/i }));
    expect(screen.getByTestId("conversation-share-summary")).toHaveValue("Prior edit");
  });

  it("owner can unshare a shared conversation", async () => {
    getConversation.mockResolvedValue(
      detail({ share_status: "shared", shared_summary: "x" }),
    );
    const ev = userEvent.setup();
    renderShare();
    await ev.click(await screen.findByTestId("conversation-unshare"));
    await waitFor(() => expect(unpublishConversation).toHaveBeenCalledWith(CLIENT, "c1"));
  });

  it("shows the server's sentence when un-sharing fails", async () => {
    const message =
      "The shared text could not be removed from search yet, so this is still shared. Please try again.";
    unpublishConversation.mockRejectedValue(
      new ApiError(502, JSON.stringify({ detail: { error: "unprojection_failed", message } })),
    );
    getConversation.mockResolvedValue(detail({ share_status: "shared", shared_summary: "x" }));
    const ev = userEvent.setup();
    renderShare();
    await ev.click(await screen.findByTestId("conversation-unshare"));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("non-owner sees a read-only indicator, no share control", async () => {
    getConversation.mockResolvedValue(detail({ is_owner: false, share_status: "shared" }));
    renderShare();
    expect(await screen.findByTestId("conversation-share-indicator")).toHaveTextContent(
      "Shared with your household",
    );
    expect(screen.queryByTestId("conversation-share-start")).toBeNull();
    expect(screen.queryByTestId("conversation-unshare")).toBeNull();
  });

  it("a chat that already has a summary is shareable at once, without asking Core for one", async () => {
    getConversation.mockResolvedValue(detail({ can_share: true }));
    renderShare();
    expect(await screen.findByTestId("conversation-share-start")).toBeInTheDocument();
    expect(requestChatSummary).not.toHaveBeenCalled();
  });

  it("a never-summarised chat asks Core for its summary once and says 'Preparing a summary…'", async () => {
    getConversation.mockResolvedValue(detail({ can_share: false, summary: "" }));
    renderShare();
    expect(await screen.findByText("Preparing a summary…")).toBeInTheDocument();
    await waitFor(() => expect(requestChatSummary).toHaveBeenCalledTimes(1));
    expect(requestChatSummary).toHaveBeenCalledWith(CLIENT, "c1");
    expect(screen.queryByTestId("conversation-share-start")).toBeNull();
  });

  it("becomes shareable when a refetch shows the summary", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    getConversation
      .mockResolvedValueOnce(detail({ can_share: false, summary: "" }))
      .mockResolvedValue(detail({ can_share: true, summary: "Now there is one" }));
    renderShare();
    expect(await screen.findByText("Preparing a summary…")).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(3000);

    expect(await screen.findByTestId("conversation-share-start")).toBeInTheDocument();
    expect(screen.queryByText("Preparing a summary…")).toBeNull();
    // It stops reading the chat once it is shareable.
    const reads = getConversation.mock.calls.length;
    await vi.advanceTimersByTimeAsync(20_000);
    expect(getConversation.mock.calls.length).toBe(reads);
  });

  it("reads the chat every 3 s for a minute, then says the summary is not ready yet", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    getConversation.mockResolvedValue(detail({ can_share: false, summary: "" }));
    renderShare();
    expect(await screen.findByText("Preparing a summary…")).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(9000);
    const readsAfter9s = getConversation.mock.calls.length;
    expect(readsAfter9s).toBeGreaterThanOrEqual(3);

    await vi.advanceTimersByTimeAsync(52_000);
    expect(await screen.findByText(/The summary is not ready yet\. Summaries wait their turn behind other background work/)).toBeInTheDocument();
    expect(screen.queryByText("Preparing a summary…")).toBeNull();
    const readsAtCap = getConversation.mock.calls.length;
    expect(readsAtCap).toBeLessThanOrEqual(22);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(getConversation.mock.calls.length).toBe(readsAtCap);
  });

  it("says why when no summary model is available, and does not poll", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    requestChatSummary.mockResolvedValue({ status: "unavailable" });
    getConversation.mockResolvedValue(detail({ can_share: false, summary: "" }));
    renderShare();
    expect(
      await screen.findByText(/Lumogis can't make a summary right now, so this chat can't be shared yet\. Summaries need a local model; an admin can check Admin → Diagnostics\./),
    ).toBeInTheDocument();
    const reads = getConversation.mock.calls.length;
    await vi.advanceTimersByTimeAsync(30_000);
    expect(getConversation.mock.calls.length).toBe(reads);
    expect(screen.queryByText("Preparing a summary…")).toBeNull();
  });

  it("a chat with nothing to summarise says what to do instead of waiting for ever", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    for (const status of ["up_to_date", "empty"] as const) {
      requestChatSummary.mockResolvedValue({ status });
      getConversation.mockResolvedValue(detail({ can_share: false, summary: "" }));
      const { unmount } = renderShare();
      expect(await screen.findByText(/Send a new message in it, and it can be shared once its summary is ready\./)).toBeInTheDocument();
      expect(screen.queryByText("Preparing a summary…")).toBeNull();
      unmount();
    }
  });

  it("a non-owner never asks for a summary", async () => {
    getConversation.mockResolvedValue(detail({ is_owner: false, can_share: false, share_status: "shared" }));
    renderShare();
    expect(await screen.findByTestId("conversation-share-indicator")).toBeInTheDocument();
    expect(requestChatSummary).not.toHaveBeenCalled();
  });
});
