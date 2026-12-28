// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the pieces around the project page (LUM-1040): the Projects block of the chat
// list, "Move to project", the Library picker, the chat row's project label, and the routes.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import type { ConversationSummary } from "../../../src/api/conversations";
import { AccessTokenStore } from "../../../src/api/tokens";
import { ConversationSidebar } from "../../../src/features/chat/ConversationSidebar";
import { MOVE_TO_PROJECT } from "../../../src/features/projects/copy";
import { LibraryPicker } from "../../../src/features/chat/LibraryPicker";
import { MoveToProjectDialog } from "../../../src/features/projects/MoveToProjectDialog";
import { ProjectsSection } from "../../../src/features/projects/ProjectsSection";
import { SRC_DIR } from "../../helpers/sourceFiles";

const NOW = "2026-12-17T10:00:00Z";
const P1 = "11111111-1111-4111-8111-111111111111";
const P2 = "22222222-2222-4222-8222-222222222222";

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const proj = (id: string, name: string, over: Record<string, unknown> = {}) => ({
  project_id: id,
  name,
  instructions: "",
  scope: "personal",
  is_owner: true,
  chat_count: 0,
  file_count: 0,
  created_at: NOW,
  updated_at: NOW,
  ...over,
});

interface Req {
  method: string;
  path: string;
  search: string;
  body: Record<string, unknown> | null;
}

function net(handler: (req: Req, url: URL) => Response | undefined = () => undefined) {
  const requests: Req[] = [];
  const impl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://x");
    const req: Req = {
      method: init?.method ?? "GET",
      path: url.pathname,
      search: url.search,
      body: typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null,
    };
    requests.push(req);
    const custom = handler(req, url);
    if (custom) return custom;
    if (req.path === "/api/v1/projects" && req.method === "GET")
      return json(200, { projects: [proj(P1, "Bathroom"), proj(P2, "Garden", { scope: "shared" })] });
    if (req.path === "/api/v1/conversations") return json(200, { conversations: [], next_cursor: null, pinned: [] });
    return json(404, { detail: { error: "unexpected" } });
  };
  return { requests, client: new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: impl as unknown as typeof fetch }) };
}

function wrap(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("ProjectsSection", () => {
  it("lists the projects, marks a shared one and the open one, and opens a project", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    wrap(<ProjectsSection client={net().client} activeProjectId={P1} onOpenProject={open} />);
    const garden = await screen.findByRole("button", { name: /Garden/ });
    expect(within(garden).getByText("Shared")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Bathroom/ })).toHaveAttribute("aria-current", "true");
    await user.click(garden);
    expect(open).toHaveBeenCalledWith(P2);
  });

  it("New project asks for a name, creates it and opens it", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    const n = net((req) =>
      req.method === "POST" && req.path === "/api/v1/projects" ? json(201, proj("33333333-3333-4333-8333-333333333333", "Kitchen")) : undefined,
    );
    wrap(<ProjectsSection client={n.client} onOpenProject={open} />);
    await user.click(await screen.findByRole("button", { name: "New project" }));
    expect(screen.getByRole("button", { name: "Create project" })).toBeDisabled();
    await user.type(screen.getByLabelText("Project name"), " Kitchen ");
    await user.click(screen.getByRole("button", { name: "Create project" }));
    await waitFor(() => expect(open).toHaveBeenCalledWith("33333333-3333-4333-8333-333333333333"));
    expect(n.requests.find((r) => r.method === "POST")?.body).toEqual({ name: "Kitchen" });
  });

  it("says so when the projects cannot be loaded, and still offers New project", async () => {
    wrap(<ProjectsSection client={net((r) => (r.path === "/api/v1/projects" ? json(503, {}) : undefined)).client} onOpenProject={() => {}} />);
    expect(await screen.findByText("Projects couldn't be loaded right now.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New project" })).toBeInTheDocument();
  });
});

describe("MoveToProjectDialog", () => {
  const chat = (over: Partial<ConversationSummary> = {}): ConversationSummary => ({
    conversation_id: "c1",
    title: "Tiles",
    summary: "",
    ended_at: NOW,
    scope: "personal",
    message_count: 2,
    project_id: P1,
    ...over,
  });

  it("marks the current project, moves into another, and takes a chat out with No project", async () => {
    const user = userEvent.setup();
    const n = net((req) => (req.method === "PUT" ? json(200, chat()) : undefined));
    const close = vi.fn();
    wrap(<MoveToProjectDialog client={n.client} chat={chat()} onOpenChange={close} />);
    const current = await screen.findByRole("button", { name: /Bathroom/ });
    expect(current).toBeDisabled();
    expect(current).toHaveAttribute("aria-current", "true");
    await user.click(screen.getByRole("button", { name: /Garden/ }));
    await waitFor(() => expect(n.requests.find((r) => r.method === "PUT")?.body).toEqual({ project_id: P2 }));
    await waitFor(() => expect(close).toHaveBeenCalledWith(false));
    await user.click(screen.getByRole("button", { name: /No project/ }));
    await waitFor(() => expect(n.requests.filter((r) => r.method === "PUT").at(-1)?.body).toEqual({ project_id: null }));
  });

  it("shows Core's refusal in plain words and stays open", async () => {
    const user = userEvent.setup();
    const n = net((req) => (req.method === "PUT" ? json(404, { detail: { error: "project_not_found" } }) : undefined));
    const close = vi.fn();
    wrap(<MoveToProjectDialog client={n.client} chat={chat({ project_id: null })} onOpenChange={close} />);
    await user.click(await screen.findByRole("button", { name: /Garden/ }));
    expect(await screen.findByText("This project is not available.")).toBeInTheDocument();
    expect(close).not.toHaveBeenCalled();
  });
});

describe("LibraryPicker", () => {
  const doc = (id: number | null, name: string, chunks = 3) => ({
    document_id: id,
    display_name: name,
    file_path: `/lib/${name}`,
    file_type: ".pdf",
    chunk_count: chunks,
    entity_count: 0,
    scope: "personal",
    status: "indexed",
    indexed_at: NOW,
    error_message: null,
  });

  it("asks for the 100 newest, searches by name as you type, and lists only documents that were read", async () => {
    const user = userEvent.setup();
    const picked = vi.fn();
    const n = net((req, url) =>
      req.path === "/api/v1/documents"
        ? json(200, {
            documents: url.searchParams.get("q")
              ? [doc(7, "bathroom-quote.pdf")]
              : [doc(1, "lease.pdf"), doc(2, "unread.pdf", 0), doc(null, "in-flight.pdf")],
          })
        : undefined,
    );
    wrap(<LibraryPicker client={n.client} open onOpenChange={() => {}} onPick={picked} />);
    expect(await screen.findByRole("button", { name: "lease.pdf" })).toBeInTheDocument();
    expect(screen.queryByText("unread.pdf")).toBeNull();
    expect(screen.queryByText("in-flight.pdf")).toBeNull();
    expect(n.requests[0]!.search).toBe("?limit=100");
    await user.type(screen.getByLabelText("Search your Library"), "bath");
    const hit = await screen.findByRole("button", { name: "bathroom-quote.pdf" });
    expect(n.requests.at(-1)!.search).toBe("?limit=100&q=bath");
    await user.click(hit);
    expect(picked).toHaveBeenCalledWith(7);
  });

  it("says 'No Library documents match' for an empty result, and the error copy when the request fails", async () => {
    const empty = net((req) => (req.path === "/api/v1/documents" ? json(200, { documents: [] }) : undefined));
    const { unmount } = wrap(<LibraryPicker client={empty.client} open onOpenChange={() => {}} onPick={() => {}} />);
    expect(await screen.findByText("No Library documents match")).toBeInTheDocument();
    unmount();
    const failing = net((req) => (req.path === "/api/v1/documents" ? json(500, {}) : undefined));
    wrap(<LibraryPicker client={failing.client} open onOpenChange={() => {}} onPick={() => {}} />);
    expect(await screen.findByText("Your Library couldn't be loaded right now.")).toBeInTheDocument();
    expect(screen.queryByText("No Library documents match")).toBeNull();
  });
});

describe("the chat row's project label and Move action", () => {
  it("shows the project's name on your own chat, none when the list does not hold it", async () => {
    const rows = [
      { conversation_id: "c1", title: "Tiles", summary: "", ended_at: NOW, scope: "personal", message_count: 2, project_id: P1, is_owner: true },
      { conversation_id: "c2", title: "Orphan", summary: "", ended_at: NOW, scope: "personal", message_count: 2, project_id: "44444444-4444-4444-8444-444444444444", is_owner: true },
    ];
    const n = net((req, url) =>
      req.path === "/api/v1/conversations"
        ? json(200, {
            conversations: url.searchParams.get("section") === "household" ? [] : rows,
            next_cursor: null,
            pinned: [],
          })
        : undefined,
    );
    wrap(<ConversationSidebar client={n.client} onOpen={() => {}} />);
    expect(await screen.findByTestId("conversation-list-project-c1")).toHaveTextContent("Bathroom");
    expect(screen.queryByTestId("conversation-list-project-c2")).toBeNull();
    expect(screen.queryByText("44444444-4444-4444-8444-444444444444")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Actions for Tiles" }));
    expect(await screen.findByRole("menuitem", { name: MOVE_TO_PROJECT })).toBeInTheDocument();
  });
});

describe("routes", () => {
  it("/chat/projects and /chat/projects/:id are declared before the conversation route, and the bare path redirects", () => {
    const app = readFileSync(path.join(SRC_DIR, "App.tsx"), "utf8");
    const project = app.indexOf('path="/chat/projects/:projectId"');
    const bare = app.indexOf('path="/chat/projects" element={<Navigate to="/chat" replace />}');
    const conversation = app.indexOf('path="/chat/:conversationId?"');
    expect(project).toBeGreaterThan(-1);
    expect(bare).toBeGreaterThan(-1);
    expect(project).toBeLessThan(conversation);
    expect(bare).toBeLessThan(conversation);
    expect(app).toContain("<ProjectPage />");
    expect(app).not.toMatch(/path="\/chat\/projects\/:projectId" element=\{<ChatPage/);
  });
});
