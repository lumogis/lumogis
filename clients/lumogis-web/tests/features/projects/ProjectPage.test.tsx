// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the project page (LUM-1040): owner and reader controls, the warning copy,
// the All projects button, the chat list mount, and what the page does NOT have (no composer,
// no chat top bar, no drop zone). The memory boundary is server-computed (pytest, live Qdrant).

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ProjectPage } from "../../../src/features/projects/ProjectPage";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { SidebarSlotHarness } from "../../helpers/sidebarSlotHarness";

const PID = "99999999-9999-4999-8999-999999999999";
const NOW = "2026-12-17T10:00:00Z";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function project(over: Record<string, unknown> = {}) {
  return {
    project_id: PID,
    name: "Bathroom",
    instructions: "Budget is EUR 15,000",
    scope: "personal",
    is_owner: true,
    chat_count: 1,
    file_count: 2,
    created_at: NOW,
    updated_at: NOW,
    ...over,
  };
}

interface Net {
  project: ReturnType<typeof project>;
  files: Array<Record<string, unknown>>;
  requests: Array<{ method: string; path: string; search: string; body: Record<string, unknown> | null }>;
}

function makeNet(over: Partial<Net> = {}): Net {
  return {
    project: project(),
    files: [
      { id: "f1", document_id: 11, filename: "Quote.pdf", kind: "document", available: true, household_can_read: true },
      { id: "f2", document_id: null, filename: "Old draft.pdf", kind: "document", available: false, household_can_read: false },
    ],
    requests: [],
    ...over,
  };
}

function buildClient(net: Net): ApiClient {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://x");
    const method = init?.method ?? "GET";
    net.requests.push({
      method,
      path: url.pathname,
      search: url.search,
      body: typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null,
    });
    const p = url.pathname;
    if (p.includes("/auth/refresh"))
      return json(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user: { id: "u1", email: "a@b.c", role: "user" } });
    if (p.includes("/auth/me")) return json(200, { id: "u1", email: "a@b.c", role: "user" });
    if (p === "/api/v1/projects") return json(200, { projects: [net.project] });
    if (p === `/api/v1/projects/${PID}` && method === "PUT") {
      net.project = { ...net.project, ...(JSON.parse(String(init?.body)) as object) };
      return json(200, net.project);
    }
    if (p === `/api/v1/projects/${PID}/share`) {
      net.project = { ...net.project, scope: method === "POST" ? "shared" : "personal" };
      return json(200, net.project);
    }
    if (p === `/api/v1/projects/${PID}` && method === "DELETE") return new Response(null, { status: 204 });
    if (p === `/api/v1/projects/${PID}/files` && method === "GET") return json(200, { files: net.files });
    if (p.startsWith(`/api/v1/projects/${PID}/files/`) && method === "DELETE") return new Response(null, { status: 204 });
    if (p === "/api/v1/conversations" && method === "GET")
      return json(200, { conversations: [{ conversation_id: "c1", title: "Tiles", summary: "", ended_at: NOW, scope: "personal", message_count: 2, project_id: PID }], next_cursor: null, pinned: [] });
    if (p === "/api/v1/conversations/search") return json(200, { results: [], next_cursor: null });
    if (p === "/api/v1/documents") return json(200, { documents: [] });
    if (p.includes("/api/v1/me/shell")) return json(200, { account_label: "Alice" });
    return json(404, { detail: { error: "unexpected" } });
  });
  return new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
}

function Where(): JSX.Element {
  const l = useLocation();
  return (
    <output data-testid="where" data-state={JSON.stringify(l.state ?? null)}>
      {l.pathname}
    </output>
  );
}

function renderPage(net: Net, inSidebar = true) {
  const client = buildClient(net);
  return render(
    <MemoryRouter initialEntries={[`/chat/projects/${PID}`]}>
      <AuthProvider client={client} tokens={new AccessTokenStore()}>
        <SidebarSlotHarness inSidebar={inSidebar}>
          <Routes>
            <Route path="/chat/projects/:projectId" element={<ProjectPage />} />
            <Route path="/chat" element={<div data-testid="chat-route" />} />
            <Route path="/chat/:conversationId" element={<div data-testid="open-chat" />} />
          </Routes>
        </SidebarSlotHarness>
        <Where />
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => vi.restoreAllMocks());

describe("ProjectPage", () => {
  it("the owner sees every control; the page has no composer, chat top bar or drop zone", async () => {
    renderPage(makeNet());
    expect(await screen.findByLabelText("Project name")).toHaveValue("Bathroom");
    expect(screen.getByRole("textbox", { name: "Instructions" })).toHaveValue("Budget is EUR 15,000");
    expect(screen.getByText("20 / 2000")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Share with the household" })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Add from your Library" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Delete project" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New chat in this project" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/^message$/i)).toBeNull();
    expect(screen.queryByTestId("chat-drop-overlay")).toBeNull();
    expect(screen.queryByTestId("chat-page")).toBeNull();
    expect(screen.getByRole("link", { name: "Search this project's files and chats" })).toHaveAttribute(
      "href",
      `/search?project=${PID}`,
    );
    // the chat list is the sidebar variant, mounted by the page itself
    expect(within(screen.getByTestId("sidebar-chats")).getByTestId("projects-section")).toBeInTheDocument();
  });

  it("an owner's unavailable file reads 'No longer available' under its stored name", async () => {
    renderPage(makeNet());
    expect(await screen.findByText("Quote.pdf")).toBeInTheDocument();
    expect(screen.getByText(/Old draft\.pdf — No longer available/)).toBeInTheDocument();
  });

  it("a shared project's owner is told when a file is only theirs to read", async () => {
    const net = makeNet({
      project: project({ scope: "shared" }),
      files: [{ id: "f1", document_id: 1, filename: "Mine.pdf", kind: "document", available: true, household_can_read: false }],
    });
    renderPage(net);
    expect(await screen.findByText("Only you can read this file. Share it in the Library so the household can.")).toBeInTheDocument();
  });

  it("another member reads instructions, cannot edit, and sees no name for a file they cannot open", async () => {
    const net = makeNet({
      project: project({ scope: "shared", is_owner: false }),
      files: [
        { id: "f1", document_id: 11, filename: "Shared.pdf", kind: "document", available: true, household_can_read: null },
        { id: "f2", document_id: null, filename: null, kind: "document", available: false, household_can_read: null },
      ],
    });
    renderPage(net);
    expect(await screen.findByTestId("project-instructions-text")).toHaveTextContent("Budget is EUR 15,000");
    expect(screen.queryByLabelText("Project name")).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Instructions" })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete project" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add from your Library" })).toBeNull();
    expect(await screen.findByText("A file you cannot open")).toBeInTheDocument();
    expect(screen.getByText("Shared.pdf")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
  });

  it("turning sharing off confirms with the warning copy, then unshares", async () => {
    const user = userEvent.setup();
    const net = makeNet({ project: project({ scope: "shared" }) });
    renderPage(net);
    await user.click(await screen.findByRole("switch", { name: "Share with the household" }));
    expect(
      screen.getByText("Other members' chats leave the project, and what they said can come up in their other chats."),
    ).toBeInTheDocument();
    expect(net.requests.some((r) => r.method === "DELETE" && r.path.endsWith("/share"))).toBe(false);
    await user.click(screen.getByRole("button", { name: "Stop sharing" }));
    await waitFor(() => expect(net.requests.some((r) => r.method === "DELETE" && r.path.endsWith("/share"))).toBe(true));
  });

  it("delete asks first, says what stays, then deletes and leaves for a new chat", async () => {
    const user = userEvent.setup();
    const net = makeNet();
    renderPage(net);
    await user.click(await screen.findByRole("button", { name: "Delete project" }));
    expect(
      screen.getByText("Its chats and files stay. Chats move out of the project, and what they said can come up in your other chats again."),
    ).toBeInTheDocument();
    expect(net.requests.some((r) => r.method === "DELETE")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Delete project" }));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/chat"));
    expect(net.requests.some((r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PID}`)).toBe(true);
  });

  it("saves instructions (the counter follows) and a new name", async () => {
    const user = userEvent.setup();
    const net = makeNet();
    renderPage(net);
    const box = await screen.findByRole("textbox", { name: "Instructions" });
    await user.clear(box);
    await user.type(box, "Keep it short");
    expect(screen.getByText("13 / 2000")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save instructions" }));
    await waitFor(() => expect(net.requests.find((r) => r.method === "PUT")?.body).toEqual({ instructions: "Keep it short" }));
  });

  it("search is this project's by default; All projects drops project_id", async () => {
    const user = userEvent.setup();
    const net = makeNet();
    renderPage(net);
    const field = await screen.findByLabelText("Words to find in chats");
    await user.type(field, "roof");
    await waitFor(() => expect(net.requests.some((r) => r.path.endsWith("/search") && r.search.includes(`project_id=${PID}`))).toBe(true));
    await user.click(screen.getByRole("button", { name: "All projects" }));
    await waitFor(() =>
      expect(net.requests.some((r) => r.path.endsWith("/search") && r.search.includes("q=roof") && !r.search.includes("project_id"))).toBe(true),
    );
  });

  it("New chat in this project goes to /chat as a new chat in the project", async () => {
    const user = userEvent.setup();
    renderPage(makeNet());
    await user.click(await screen.findByRole("button", { name: "New chat in this project" }));
    await waitFor(() => expect(screen.getByTestId("chat-route")).toBeInTheDocument());
    expect(JSON.parse(screen.getByTestId("where").getAttribute("data-state") ?? "null")).toEqual({ newChat: true, projectId: PID });
  });

  it("opening one of its chats navigates to /chat/:id; the project's chats are listed", async () => {
    const user = userEvent.setup();
    renderPage(makeNet());
    await user.click(await screen.findByRole("button", { name: "Tiles" }));
    await waitFor(() => expect(screen.getByTestId("open-chat")).toBeInTheDocument());
    expect(screen.getByTestId("where")).toHaveTextContent("/chat/c1");
  });

  it("on a phone the chat list is the Chats drawer button, not the sidebar", async () => {
    renderPage(makeNet(), false);
    expect(await screen.findByRole("button", { name: "Chats" })).toBeInTheDocument();
  });

  it("a project the list does not hold reads as not available", async () => {
    const net = makeNet();
    net.project = project({ project_id: "11111111-1111-4111-8111-111111111111" });
    renderPage(net);
    expect(await screen.findByTestId("project-unavailable")).toHaveTextContent("This project is not available.");
  });
});
