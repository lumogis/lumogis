// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ChatsSearchGroup } from "../../../src/features/memory/ChatsSearchGroup";
import { hit, searchSetup } from "../chat/chatSearchHarness";

vi.mock("../../../src/pwa/useOnlineStatus", () => ({ useOnlineStatus: () => true }));

const auth = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: auth.client }) }));

function Where(): JSX.Element {
  const l = useLocation();
  return <p data-testid="where">{l.pathname + l.search}</p>;
}

function mount(query: string, answer: Parameters<typeof searchSetup>[0]) {
  const ctx = searchSetup(answer);
  auth.client = ctx.client;
  render(
    <ctx.wrap>
      <MemoryRouter>
        <Routes>
          <Route path="*" element={<><ChatsSearchGroup query={query} /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </ctx.wrap>,
  );
  return ctx;
}

describe("ChatsSearchGroup (LUM-1049, W7)", () => {
  it("under two letters it shows the hint and sends no request", async () => {
    const ctx = mount("a", () => ({ results: [] }));
    expect(screen.getByText("Type at least 2 letters to search chats.")).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 30));
    expect(ctx.urls).toHaveLength(0);
  });

  it("an empty query invites typing", () => {
    mount("", () => ({ results: [] }));
    expect(screen.getByText("Type to search your chats.")).toBeInTheDocument();
  });

  it("asks for five, shows at most five, and Show all in chats opens the list's search on the words", async () => {
    const results = Array.from({ length: 5 }, (_, i) => hit({ conversation_id: `c${i}`, title: `Chat ${i}` }));
    const ctx = mount("roof quote", () => ({ results, next_cursor: "more" }));
    const list = await screen.findByRole("list", { name: "Matching chats" });
    expect(within(list).getAllByRole("link")).toHaveLength(5);
    expect(ctx.urls[0]!.searchParams.get("limit")).toBe("5");
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(screen.getByRole("link", { name: "Show all in chats" })).toHaveAttribute("href", "/chat?search=roof+quote");
  });

  it("a result opens its chat at the message", async () => {
    mount("roofer", () => ({ results: [hit()] }));
    await userEvent.setup().click(await screen.findByRole("link", { name: /Roof quote/ }));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(`/chat/${hit().conversation_id}?m=m-1`));
  });

  it("W12 a term ending in a lone surrogate still builds the Show all link", async () => {
    mount("roof\uD83D", () => ({ results: [hit()] }));
    const link = await screen.findByRole("link", { name: "Show all in chats" });
    expect(link.getAttribute("href")).toMatch(/^\/chat\?search=roof/);
  });
});
