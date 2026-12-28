// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Search page: one group per kind, each with its own request, narrowed by kind and project.
//
//   W1  filters read from and write to the URL; Back returns to the same search
//   W2  one kind sends no request for the others
//   W3  a project narrows documents and chats only
//   W4  every row is a link to its item; an email row links to the Email page's search
//   W5  with nothing typed the latest items show
//   W6  degraded, failed, offline and no-result lines
//   W7  no mailbox: no Email group and no request
//   W9  a project that is gone clears the filter
//   W11 a project with nothing typed sends no search
//   SN  the Notes group (LUM-977)

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider, useUser } from "../../../src/auth/AuthProvider";
import { SearchPage } from "../../../src/features/memory/SearchPage";
import { removeNoteFromCaches, writeAckToCaches } from "../../../src/features/capture/useNotesList";
import { putDeviceNote, type NoteFields } from "../../../src/pwa/captureOutbox";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { listItem, OWNER, setNavigatorOnline, wipeDevice } from "../capture/harness";
import { hit as chatHit } from "../chat/chatSearchHarness";
import { useLocation, useNavigate, useNavigationType } from "react-router-dom";

// ── Helpers ────────────────────────────────────────────────────────────────

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const me = { id: "u1", email: "alice@home.lan", role: "user" };

const DOC = {
  document_id: 7,
  display_name: "Lumogis plan.pdf",
  file_path: "/uploads/plan.pdf",
  file_type: ".pdf",
  scope: "personal",
  is_owner: true,
  indexed_at: "2026-01-01T00:00:00Z",
  matched_in: ["name", "content"],
  name_highlights: [{ start: 0, end: 7 }],
  excerpt: "the lumogis roof",
  highlights: [{ start: 4, end: 11 }],
  projects: [{ project_id: "p1", name: "Job hunt" }],
};

const PROJECT = {
  project_id: "p1",
  name: "Lumogis job hunt",
  instructions: "",
  scope: "personal",
  is_owner: true,
  chat_count: 0,
  file_count: 0,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const ENTITY = {
  entity_id: "ent-abc",
  name: "Lumogis",
  type: "Project",
  aliases: [],
  summary: null,
  sources: [],
  scope: "personal",
  owner_user_id: null,
};

const MAIL = {
  signal_id: "s1",
  source_id: "m1",
  title: "Lumogis invoice",
  url: "imap://x",
  category: "",
  category_label: "",
  scope: "personal",
  published_at: "2026-01-02T00:00:00Z",
  content_summary: "",
  from_display: "Roofer",
  matched_in: ["subject"],
  snippet: "",
};

type Answer = (url: URL) => Response | Promise<Response>;
type Overrides = Partial<
  Record<"documents" | "recentDocuments" | "kgSearch" | "captures" | "chats" | "projects" | "sources" | "email", Answer>
>;

const NOTE_HITS = {
  captures: [listItem({ id: "cap-1", title: "Lumogis notes for the trip", text: "Pack the charger" })],
  total: 1,
  limit: 30,
  offset: 0,
};
const notesAnswer = (ids: string[], title = (id: string) => `Note ${id}`) =>
  jsonResponse(200, {
    captures: ids.map((id) => listItem({ id, title: title(id), text: "" })),
    total: ids.length,
    limit: 30,
    offset: 0,
  });

function buildClient(o: Overrides = {}) {
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: string) => {
    const url = new URL(String(input), "http://x");
    const path = url.pathname;
    const answer = (key: keyof Overrides, body: unknown) => (o[key] ? o[key]!(url) : jsonResponse(200, body));
    if (path === "/api/v1/auth/refresh")
      return jsonResponse(200, { access_token: "tok-test", token_type: "bearer", expires_in: 900, user: me });
    if (path === "/api/v1/auth/me") return jsonResponse(200, me);
    if (path === "/api/v1/documents/search") return answer("documents", { hits: [DOC], degraded: false, reason: null });
    if (path === "/api/v1/documents")
      return answer("recentDocuments", {
        documents: [
          { ...DOC, chunk_count: 1, entity_count: 0, status: "indexed", error_message: null },
          { ...DOC, document_id: null, in_flight_job_id: 3, display_name: "reading.pdf", status: "indexing" },
        ],
      });
    if (path === "/api/v1/conversations/search") return answer("chats", { results: [chatHit()], next_cursor: null });
    if (path === "/api/v1/conversations") return jsonResponse(200, { conversations: [chatHit({ title: "Recent chat" })] });
    if (path === "/api/v1/captures") return answer("captures", NOTE_HITS);
    if (path === "/api/v1/projects") return answer("projects", { projects: [PROJECT] });
    if (path === "/api/v1/kg/search") return answer("kgSearch", { entities: [ENTITY] });
    if (path === "/api/v1/kg/entities")
      return jsonResponse(200, { entities: [{ ...ENTITY, name: "Recent entry" }], counts: {}, total: 1 });
    if (path === "/sources") return answer("sources", { sources: [{ id: "m1", source_type: "imap" }], total: 1 });
    if (path === "/api/v1/email/search")
      return answer("email", { hits: [MAIL], counts: {}, fields: "all", truncated: false, searched_from: null });
    return jsonResponse(404, { error: "not_found" });
  });

  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  return { tokens, client, fetchImpl };
}

function Probe(): JSX.Element {
  const loc = useLocation();
  const nav = useNavigationType();
  const navigate = useNavigate();
  return (
    <>
      <span data-testid="probe" data-nav={nav}>{loc.pathname + loc.search}</span>
      {/* Stands in for history or a link changing the URL while the page is open. */}
      <button type="button" onClick={() => navigate("/search?q=charger")}>go elsewhere</button>
    </>
  );
}

/** As in the app, the page mounts once signed in: signing in empties the query cache. */
let queryClient: QueryClient;
function SignedIn(): JSX.Element | null {
  queryClient = useQueryClient();
  return useUser() ? <SearchPage /> : null;
}

function mountSearchPage(overrides: Overrides = {}, route = "/search") {
  const { tokens, client, fetchImpl } = buildClient(overrides);
  renderWithRouter(
    <AuthProvider client={client} tokens={tokens}>
      <SignedIn />
      <Probe />
    </AuthProvider>,
    { route },
  );
  return { client, fetchImpl };
}

const calls = (fetchImpl: ReturnType<typeof vi.fn>): URL[] =>
  fetchImpl.mock.calls.map((c) => new URL(String(c[0]), "http://x"));
const callsTo = (fetchImpl: ReturnType<typeof vi.fn>, path: string): URL[] =>
  calls(fetchImpl).filter((u) => u.pathname === path);
const capturesCalls = (fetchImpl: ReturnType<typeof vi.fn>): string[] =>
  callsTo(fetchImpl, "/api/v1/captures").map((u) => u.search);

const region = (name: string) => screen.findByRole("region", { name });
const headings = () => screen.queryAllByRole("heading", { level: 2 }).map((h) => h.textContent);

const user = userEvent.setup({ delay: null });

const search = async (words: string): Promise<void> => {
  const box = await screen.findByRole("textbox", { name: /search query/i });
  await user.clear(box);
  if (words) await user.type(box, words);
  await act(async () => {
    vi.advanceTimersByTime(400);
  });
};

beforeEach(async () => {
  await wipeDevice();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  vi.useRealTimers();
  setNavigatorOnline(true);
});

// ── Tests ─────────────────────────────────────────────────────────────────

describe("SearchPage", () => {
  it("links to What Lumogis knows, even with an empty query (LUM-161)", async () => {
    mountSearchPage();
    const link = await screen.findByRole("link", { name: /browse what lumogis knows/i });
    expect(link).toHaveAttribute("href", "/entities");
  });

  it("W5 nothing typed shows the latest items of each kind, without email", async () => {
    const { fetchImpl } = mountSearchPage();
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toHaveAttribute("href", "/documents/7");
    expect(screen.queryByText("reading.pdf")).toBeNull();
    expect((await screen.findByRole("link", { name: /Recent chat/ })).getAttribute("href")).toMatch(/^\/chat\//);
    expect(await screen.findByRole("link", { name: /Lumogis notes for the trip/ })).toHaveAttribute("href", "/capture/cap-1");
    expect(await screen.findByRole("link", { name: /Lumogis job hunt/ })).toHaveAttribute("href", "/chat/projects/p1");
    expect(await screen.findByRole("link", { name: /Recent entry/ })).toHaveAttribute("href", "/entities/ent-abc");
    await waitFor(() => expect(headings()).toEqual(["Documents", "Chats", "Notes", "Projects", "Entries"]));
    expect(callsTo(fetchImpl, "/api/v1/documents")[0]!.searchParams.get("limit")).toBe("5");
    expect(callsTo(fetchImpl, "/api/v1/documents/search")).toEqual([]);
    expect(callsTo(fetchImpl, "/api/v1/email/search")).toEqual([]);
  });

  it("W4 every group's row is a link to its item, and an email row opens the Email search", async () => {
    mountSearchPage();
    await search("lumogis");
    const link = async (group: string, name: RegExp) => within(await region(group)).findByRole("link", { name });
    expect(await link("Document results", /Lumogis plan\.pdf/)).toHaveAttribute("href", "/documents/7");
    expect(await link("Chat results", /Roof quote/)).toHaveAttribute(
      "href",
      `/chat/${chatHit().conversation_id}?m=m-1`,
    );
    expect(await link("Note results", /trip/)).toHaveAttribute("href", "/capture/cap-1");
    expect(await link("Project results", /job hunt/)).toHaveAttribute("href", "/chat/projects/p1");
    expect(await link("Entry results", /^Lumogis/)).toHaveAttribute("href", "/entities/ent-abc");
    expect(await link("Email results", /Lumogis invoice/)).toHaveAttribute("href", "/email?q=lumogis");
    expect(headings()).toEqual(["Documents", "Chats", "Notes", "Projects", "Entries", "Email"]);
    const docs = await region("Document results");
    expect(within(docs).getByText("In project: Job hunt")).toBeInTheDocument();
    expect(docs.querySelectorAll("mark")).toHaveLength(2);
    expect(docs.textContent).not.toContain("%");
  });

  it("W1 the filters live in the URL, replaced, and a link with them opens the same search", async () => {
    mountSearchPage({}, "/search?q=lumogis&kind=documents");
    expect(await screen.findByRole("textbox", { name: /search query/i })).toHaveValue("lumogis");
    await region("Document results");
    expect(headings()).toEqual(["Documents"]);
    const filter = screen.getByTestId("search-kind-filter");
    expect(within(filter).getByRole("button", { name: "Documents" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(filter).getByRole("button", { name: "Notes" }));
    expect(screen.getByTestId("probe")).toHaveTextContent("/search?q=lumogis&kind=notes");
    expect(screen.getByTestId("probe")).toHaveAttribute("data-nav", "REPLACE");
    await user.click(within(filter).getByRole("button", { name: "All" }));
    expect(screen.getByTestId("probe").textContent).toBe("/search?q=lumogis");
  });

  it("W2 one kind sends no request for the others", async () => {
    const { fetchImpl } = mountSearchPage({}, "/search?q=lumogis&kind=documents");
    await screen.findByRole("link", { name: /Lumogis plan\.pdf/ });
    for (const path of [
      "/api/v1/conversations/search",
      "/api/v1/captures",
      "/api/v1/kg/search",
      "/api/v1/email/search",
    ]) {
      expect(callsTo(fetchImpl, path)).toEqual([]);
    }
    expect(callsTo(fetchImpl, "/api/v1/documents/search")[0]!.searchParams.get("limit")).toBe("50");
  });

  it("W3 a project narrows documents and chats only, and only those kinds are offered", async () => {
    const { fetchImpl } = mountSearchPage({}, "/search?q=lumogis&project=p1&kind=entries");
    await screen.findByRole("link", { name: /Lumogis plan\.pdf/ });
    await screen.findByRole("link", { name: /Roof quote/ });
    expect(headings()).toEqual(["Documents", "Chats"]);
    expect(callsTo(fetchImpl, "/api/v1/documents/search")[0]!.searchParams.get("project_id")).toBe("p1");
    expect(callsTo(fetchImpl, "/api/v1/conversations/search")[0]!.searchParams.get("project_id")).toBe("p1");
    for (const path of ["/api/v1/captures", "/api/v1/kg/search", "/api/v1/email/search"]) {
      expect(callsTo(fetchImpl, path)).toEqual([]);
    }
    const filter = screen.getByTestId("search-kind-filter");
    expect(within(filter).getAllByRole("button").map((b) => b.textContent)).toEqual(["All", "Documents", "Chats"]);
    expect(screen.getByRole("combobox", { name: "Project" })).toHaveTextContent("Lumogis job hunt");
    await user.click(await screen.findByRole("button", { name: "Show all chats" }));
    expect(screen.getByTestId("probe")).toHaveTextContent("kind=chats");
  });

  it("W11 a project with nothing typed sends no search and lists nothing", async () => {
    const { fetchImpl } = mountSearchPage({}, "/search?project=p1");
    expect(await screen.findByText("Type to search this project's files and chats.")).toBeInTheDocument();
    await screen.findByRole("combobox", { name: "Project" });
    expect(headings()).toEqual([]);
    expect(callsTo(fetchImpl, "/api/v1/documents/search")).toEqual([]);
    expect(callsTo(fetchImpl, "/api/v1/documents")).toEqual([]);
  });

  it("W9 a project that is gone clears the filter and says so", async () => {
    const { fetchImpl } = mountSearchPage(
      { documents: (url) =>
          url.searchParams.has("project_id")
            ? jsonResponse(404, { detail: { error: "project_not_found" } })
            : jsonResponse(200, { hits: [DOC], degraded: false, reason: null }) },
      "/search?q=lumogis&project=p1",
    );
    expect(await screen.findByText("That project is no longer available.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("probe").textContent).toBe("/search?q=lumogis"));
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toBeInTheDocument();
    expect(callsTo(fetchImpl, "/api/v1/documents/search").filter((u) => u.searchParams.has("project_id"))).toHaveLength(1);
  });

  it("W9 a project that is not in the member's list clears the filter too", async () => {
    mountSearchPage({}, "/search?project=nope");
    expect(await screen.findByText("That project is no longer available.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("probe").textContent).toBe("/search"));
  });

  it("W6 names only: says so and still lists the hit", async () => {
    mountSearchPage({ documents: () => jsonResponse(200, { hits: [DOC], degraded: true, reason: "embedder_not_ready" }) });
    await search("lumogis");
    expect(await screen.findByText("Searching file names only for now.")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toBeInTheDocument();
  });

  it("W6 a failed documents search says so, and the other groups still answer", async () => {
    mountSearchPage({ documents: () => jsonResponse(503, { detail: { error: "search_unavailable" } }) });
    await search("lumogis");
    const docs = await region("Document results");
    expect(await within(docs).findByRole("alert")).toHaveTextContent("Documents couldn't be searched right now.");
    expect(within(docs).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: /Lumogis notes for the trip/ })).toBeInTheDocument();
  });

  it("W6 offline: no search goes out for documents", async () => {
    const { fetchImpl } = mountSearchPage();
    await screen.findByRole("textbox", { name: /search query/i });
    setNavigatorOnline(false);
    await search("lumogis");
    expect(await screen.findByText("Documents can be searched when you're online.")).toBeInTheDocument();
    expect(callsTo(fetchImpl, "/api/v1/documents/search")).toEqual([]);
  });

  it("W6 offline: the Entries group says so instead of loading", async () => {
    mountSearchPage();
    await screen.findByRole("textbox", { name: /search query/i });
    setNavigatorOnline(false);
    await search("lumogis");
    const entries = await region("Entry results");
    expect(within(entries).getByText("Entries can be searched when you're online.")).toBeInTheDocument();
    expect(within(entries).queryByText("Searching entries…")).toBeNull();
  });

  it("W6 offline with nothing typed: the latest items say so instead of loading", async () => {
    // Signed in on a search, so nothing recent is held when the connection goes. The project list,
    // which the page asks for at once, never answers.
    mountSearchPage({ projects: () => new Promise<Response>(() => {}) }, "/search?q=lumogis");
    await screen.findByRole("textbox", { name: /search query/i });
    setNavigatorOnline(false);
    await search("");
    for (const noun of ["documents", "chats", "notes", "projects", "entries"]) {
      expect(await screen.findByText(`Your ${noun} can be shown when you're online.`)).toBeInTheDocument();
    }
    expect(screen.queryByText(/^Loading /)).toBeNull();
  });

  it("W6 nothing found has a line in each group", async () => {
    mountSearchPage({
      documents: () => jsonResponse(200, { hits: [], degraded: false, reason: null }),
      kgSearch: () => jsonResponse(200, { entities: [] }),
      projects: () => jsonResponse(200, { projects: [] }),
    });
    await search("xyz");
    expect(await screen.findByText("No documents match.")).toBeInTheDocument();
    expect(await screen.findByText("No entries match.")).toBeInTheDocument();
    expect(await screen.findByText("No projects match.")).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Project" })).toBeNull();
  });

  it("one letter searches neither documents nor email", async () => {
    const { fetchImpl } = mountSearchPage();
    await search("l");
    expect(await screen.findByText("Type at least 2 letters to search documents.")).toBeInTheDocument();
    expect(await screen.findByText("Type at least 3 letters to search email.")).toBeInTheDocument();
    expect(callsTo(fetchImpl, "/api/v1/documents/search")).toEqual([]);
    expect(callsTo(fetchImpl, "/api/v1/email/search")).toEqual([]);
  });

  it("W7 without a mailbox there is no Email kind, group or request", async () => {
    const { fetchImpl } = mountSearchPage(
      { sources: () => jsonResponse(200, { sources: [], total: 0 }) },
      "/search?q=lumogis&kind=email",
    );
    await screen.findByRole("link", { name: /Lumogis plan\.pdf/ });
    expect(headings()).not.toContain("Email");
    expect(within(screen.getByTestId("search-kind-filter")).queryByRole("button", { name: "Email" })).toBeNull();
    expect(callsTo(fetchImpl, "/api/v1/email/search")).toEqual([]);
  });

  it("a busy email search says so", async () => {
    mountSearchPage({ email: () => jsonResponse(429, { detail: "rate_limited" }) });
    await search("lumogis");
    expect(await screen.findByText("Email search is busy, try again in a moment.")).toBeInTheDocument();
  });

  it("Show all narrows the page to that kind", async () => {
    const many = Array.from({ length: 5 }, (_, i) => ({ ...DOC, document_id: i + 1, display_name: `d${i}.pdf` }));
    mountSearchPage({ documents: () => jsonResponse(200, { hits: many, degraded: false, reason: null }) });
    await search("lumogis");
    await user.click(await screen.findByRole("button", { name: "Show all documents" }));
    expect(screen.getByTestId("probe")).toHaveTextContent("/search?q=lumogis&kind=documents");
  });

  it("the household filter narrows entries (LUM-581)", async () => {
    mountSearchPage({
      kgSearch: () =>
        jsonResponse(200, {
          entities: [
            { ...ENTITY, entity_id: "e1", name: "Acme", share_status: "shared" },
            { ...ENTITY, entity_id: "e2", name: "Beta", share_status: "personal" },
          ],
        }),
    });
    await search("co");
    expect(await screen.findByRole("link", { name: /Beta/ })).toBeInTheDocument();
    expect(within(screen.getByRole("link", { name: /Acme/ })).getByText("Shared")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /shared with household/i }));
    expect(screen.queryByRole("link", { name: /Beta/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Acme/ })).toBeInTheDocument();
  });

  it("a project the chat search no longer finds clears the filter on the Chats view", async () => {
    const { fetchImpl } = mountSearchPage(
      { chats: (url) =>
          url.searchParams.has("project_id")
            ? jsonResponse(404, { detail: { error: "project_not_found" } })
            : jsonResponse(200, { results: [chatHit()], next_cursor: null }) },
      "/search?q=lumogis&project=p1&kind=chats",
    );
    expect(await screen.findByText("That project is no longer available.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("probe").textContent).toBe("/search?q=lumogis&kind=chats"));
    expect(await screen.findByRole("link", { name: /Roof quote/ })).toBeInTheDocument();
    // Asking again for the gone project is how the page looped on a busy machine.
    expect(callsTo(fetchImpl, "/api/v1/conversations/search").filter((u) => u.searchParams.has("project_id"))).toHaveLength(1);
  });

  it("the household filter keeps Show all entries while more entries may follow", async () => {
    const entities = Array.from({ length: 10 }, (_, i) => ({ ...ENTITY, entity_id: `e${i}`, share_status: "personal" }));
    mountSearchPage({ kgSearch: () => jsonResponse(200, { entities }) });
    await search("co");
    const entries = await region("Entry results");
    await within(entries).findByRole("list", { name: "Matching entries" });
    await user.click(within(entries).getByRole("checkbox", { name: /shared with household/i }));
    expect(within(entries).getByText("No shared entries among the first results.")).toBeInTheDocument();
    await user.click(within(entries).getByRole("button", { name: "Show all entries" }));
    expect(screen.getByTestId("probe")).toHaveTextContent("kind=entries");
  });

  it("recent notes are read again after a synced edit or a delete", async () => {
    let title = "Old words";
    let ids = ["cap-1"];
    mountSearchPage({ captures: () => notesAnswer(ids, () => title) });
    await screen.findByRole("link", { name: /Old words/ });
    title = "New words";
    act(() => writeAckToCaches(queryClient, { serverId: "cap-1", sent: { title }, attachments: [], uploadedNow: 0 }));
    expect(await screen.findByRole("link", { name: /New words/ })).toBeInTheDocument();
    ids = [];
    act(() => removeNoteFromCaches(queryClient, "cap-1"));
    await waitFor(() => expect(screen.queryByRole("link", { name: /New words/ })).toBeNull());
  });

  // ── Notes group (LUM-977) ──────────────────────────────────────────────
  // What matches, and that it is the member's own notes only, is the server's job (ADR 327,
  // pytest). These cases cover what the page does with the answer.

  const noteLinks = async (): Promise<HTMLElement[]> =>
    within(await screen.findByRole("list", { name: "Matching notes" })).getAllByRole("link");

  it("SN1 a matching note opens its note, and Show all in Notes opens the Notes page on the same words", async () => {
    mountSearchPage();
    await search("lumogis");
    const note = await screen.findByRole("link", { name: /Lumogis notes for the trip/ });
    expect(note).toHaveAttribute("href", "/capture/cap-1");
    expect(screen.getByRole("link", { name: "Show all in Notes" })).toHaveAttribute("href", "/capture?q=lumogis");
    // Notes stay out of the document results.
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Document results" })).queryByText(/notes for the trip/)).toBeNull();
  });

  it("SN1b the Show all link carries the words encoded", async () => {
    mountSearchPage();
    await search("a&b c");
    expect(await screen.findByRole("link", { name: "Show all in Notes" })).toHaveAttribute(
      "href",
      `/capture?q=${encodeURIComponent("a&b c")}`,
    );
  });

  it("SN2 shows at most five notes; Show all is not one of them", async () => {
    mountSearchPage({ captures: () => notesAnswer(["a", "b", "c", "d", "e", "f", "g"]) });
    await search("note");
    await waitFor(async () => expect(await noteLinks()).toHaveLength(5));
    expect(screen.getByRole("link", { name: "Show all in Notes" })).toBeInTheDocument();
  });

  it("SN3 a failed notes search says so, and the documents still show", async () => {
    mountSearchPage({ captures: () => jsonResponse(503, { detail: "down" }) });
    await search("lumogis");
    expect(await screen.findByTestId("search-notes-error")).toHaveTextContent("Notes couldn't be searched right now.");
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("SN3b after a failed notes search, this device's matching notes still show", async () => {
    await putDeviceNote("dev-2", OWNER, { text: "lumogis note kept here" }, { origin: "new", base: null, sessionId: "s" });
    mountSearchPage({ captures: () => jsonResponse(503, { detail: "down" }) });
    await search("lumogis");
    await screen.findByTestId("search-notes-error");
    expect(await screen.findByRole("link", { name: /lumogis note kept here/ })).toHaveAttribute("href", "/capture/device/dev-2");
    expect(screen.queryByText("No notes match.")).toBeNull();
  });

  it("SN9 a URL change while the page is open updates the box and the results, and is not written back", async () => {
    mountSearchPage({}, "/search?q=lumogis");
    await screen.findByRole("link", { name: /Lumogis notes for the trip/ });
    await user.click(screen.getByRole("button", { name: "go elsewhere" }));
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByRole("textbox", { name: /search query/i })).toHaveValue("charger");
    expect(screen.getByTestId("probe")).toHaveTextContent("/search?q=charger");
    expect(screen.getByTestId("probe")).toHaveAttribute("data-nav", "PUSH");
  });

  it("SN4 offline: only this device's notes, and it says so", async () => {
    await putDeviceNote("dev-1", OWNER, { text: "lumogis offline idea" }, { origin: "new", base: null, sessionId: "s" });
    const { fetchImpl } = mountSearchPage();
    await screen.findByRole("textbox", { name: /search query/i });
    setNavigatorOnline(false);
    await search("lumogis");
    expect(await screen.findByTestId("search-notes-offline")).toHaveTextContent("Searching notes on this device only.");
    const link = await screen.findByRole("link", { name: /lumogis offline idea/ });
    expect(link).toHaveAttribute("href", "/capture/device/dev-1");
    expect(link).toHaveTextContent("Not synced");
    expect(capturesCalls(fetchImpl).filter((u) => u.includes("q="))).toEqual([]);
  });

  it("SN5 one letter does not search notes", async () => {
    const { fetchImpl } = mountSearchPage();
    await search("l");
    expect(await screen.findByText("Type at least 2 letters to search notes.")).toBeInTheDocument();
    expect(capturesCalls(fetchImpl).filter((u) => u.includes("q="))).toEqual([]);
  });

  it("SN6 an unsent edit of a matched note shows the edit's words, not the server's", async () => {
    const base: NoteFields = { title: "Lumogis notes for the trip", text: "Pack the charger", url: null, in_chat: true, pinned: false };
    await putDeviceNote(
      "edit-1",
      OWNER,
      { title: "Lumogis notes, edited here" },
      { origin: "edit", serverCaptureId: "cap-1", base, sessionId: "s" },
    );
    mountSearchPage();
    await search("lumogis");
    const link = await screen.findByRole("link", { name: /Lumogis notes, edited here/ });
    expect(link).toHaveAttribute("href", "/capture/cap-1");
    expect(link).toHaveTextContent("Not synced");
    expect(screen.queryByText("Lumogis notes for the trip")).toBeNull();
  });

  it("SN7 the words live in the URL: a link to /search?q= opens the results, and typing replaces the entry", async () => {
    mountSearchPage({}, "/search?q=lumogis");
    expect(await screen.findByRole("textbox", { name: /search query/i })).toHaveValue("lumogis");
    expect(await screen.findByRole("link", { name: /Lumogis plan\.pdf/ })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: /Lumogis notes for the trip/ })).toBeInTheDocument();
    await search("trip");
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("/search?q=trip"));
    expect(screen.getByTestId("probe")).toHaveAttribute("data-nav", "REPLACE");
  });

  it("SN8 notes found for the previous words never show under new words before their answer", async () => {
    let release: (() => void) | null = null;
    mountSearchPage({
      captures: (url) => {
        if (url.searchParams.get("q") === "lumogis") return jsonResponse(200, NOTE_HITS);
        return new Promise<Response>((resolve) => {
          release = () => resolve(notesAnswer(["t1"], () => "Trip plan"));
        });
      },
    });
    await search("lumogis");
    await screen.findByRole("link", { name: /Lumogis notes for the trip/ });
    await search("trip");
    await waitFor(() => expect(release).not.toBeNull());
    expect(screen.queryByRole("link", { name: /Lumogis notes for the trip/ })).toBeNull();
    await act(async () => {
      release?.();
    });
    expect(await screen.findByRole("link", { name: /Trip plan/ })).toBeInTheDocument();
  });
});
