// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the long-chat notice component alone (LUM-1013). Whether it shows, and
// stays, on the page is covered in ChatPage.test.tsx (W13); the flow behind the button in
// useSummaryCarryOver.test.tsx (W14, W15).

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../../src/api/client";
import {
  LONG_CHAT_NEAR_COPY,
  LONG_CHAT_OVER_COPY,
  LongChatNotice,
  SUMMARISING_COPY,
  SUMMARY_FAILED_COPY,
  SUMMARY_UNAVAILABLE_COPY,
} from "../../../src/features/chat/LongChatNotice";

type Status = "queued" | "up_to_date" | "pending" | "empty" | "unavailable";

function client(summarise: Status, cont: () => Promise<unknown> = async () => ({ seed_messages: [], conversation_id: null })) {
  return {
    postJson: vi.fn(async (path: string) => (path.endsWith("/summarise") ? { status: summarise } : cont())),
  } as unknown as ApiClient;
}

function renderNotice(over: Partial<React.ComponentProps<typeof LongChatNotice>> = {}) {
  const props = {
    client: client("up_to_date"),
    conversationId: "c1",
    state: "near" as const,
    onSeed: vi.fn(),
    onPlainNewChat: vi.fn(),
    onNewChat: vi.fn(),
    onDismiss: vi.fn(),
    ...over,
  };
  render(<LongChatNotice {...props} />);
  return props;
}

describe("LongChatNotice", () => {
  it("says what Lumogis does, by state, in a labelled region that is not an alert", () => {
    const { unmount } = render(
      <LongChatNotice
        client={client("up_to_date")}
        conversationId="c1"
        state="near"
        onSeed={vi.fn()}
        onPlainNewChat={vi.fn()}
        onNewChat={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    const region = screen.getByRole("region", { name: "Long chat" });
    expect(region).toHaveTextContent(LONG_CHAT_NEAR_COPY);
    expect(screen.queryByRole("alert")).toBeNull();
    unmount();
    renderNotice({ state: "over" });
    expect(screen.getByTestId("long-chat-notice")).toHaveTextContent(LONG_CHAT_OVER_COPY);
  });

  it("Start a new chat with a summary hands the seed over; Dismiss calls onDismiss", async () => {
    const user = userEvent.setup();
    const seed = [{ role: "user" as const, content: "[Prior conversation context]\nSummary: x" }];
    const props = renderNotice({ client: client("up_to_date", async () => ({ seed_messages: seed, conversation_id: null })) });
    await user.click(screen.getByRole("button", { name: "Start a new chat with a summary" }));
    await waitFor(() => expect(props.onSeed).toHaveBeenCalledWith(seed));
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(props.onDismiss).toHaveBeenCalledTimes(1);
  });

  it("shows Summarising… in a status while it works, with the button disabled", async () => {
    const user = userEvent.setup();
    let release: (v: unknown) => void = () => undefined;
    const slow = {
      postJson: vi.fn(() => new Promise((r) => (release = r))),
    } as unknown as ApiClient;
    renderNotice({ client: slow });
    await user.click(screen.getByRole("button", { name: "Start a new chat with a summary" }));
    expect(await screen.findByRole("status")).toHaveTextContent(SUMMARISING_COPY);
    expect(screen.getByRole("button", { name: "Start a new chat with a summary" })).toBeDisabled();
    release({ status: "empty" });
  });

  it("failed: an alert, the button still there to retry, and a New chat button", async () => {
    const user = userEvent.setup();
    const props = renderNotice({
      client: client("up_to_date", async () => {
        throw new Error("409");
      }),
    });
    await user.click(screen.getByRole("button", { name: "Start a new chat with a summary" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(SUMMARY_FAILED_COPY);
    expect(screen.getByRole("button", { name: "Start a new chat with a summary" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(props.onNewChat).toHaveBeenCalledTimes(1);
  });

  it("unavailable: its copy and New chat only", async () => {
    const user = userEvent.setup();
    renderNotice({ client: client("unavailable") });
    await user.click(screen.getByRole("button", { name: "Start a new chat with a summary" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(SUMMARY_UNAVAILABLE_COPY);
    expect(screen.queryByRole("button", { name: "Start a new chat with a summary" })).toBeNull();
    expect(screen.getByRole("button", { name: "New chat" })).toBeInTheDocument();
  });

  it("empty: starts a plain new chat", async () => {
    const user = userEvent.setup();
    const props = renderNotice({ client: client("empty") });
    await user.click(screen.getByRole("button", { name: "Start a new chat with a summary" }));
    await waitFor(() => expect(props.onPlainNewChat).toHaveBeenCalledTimes(1));
  });
});
