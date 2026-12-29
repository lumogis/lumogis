// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the notes page (LUM-977 step 2b, G1–G20): the grid, its marks, the + button, the
// older-notes offer, notes kept on this device, and a share. Real router and AuthProvider over the
// in-memory capture server; notes kept on the device are real rows on fake-indexeddb.

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { get, set } from "idb-keyval";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MemoryRouter, Route, Routes } from "react-router-dom";

import { Toaster } from "../../../src/components/ui/sonner";
import { AuthProvider, RequireAuth } from "../../../src/auth/AuthProvider";
import { CapturePage } from "../../../src/features/capture/CapturePage";
import { NoteEditorPage } from "../../../src/features/capture/NoteEditorPage";
import { __setNoteEngineOptionsForTests } from "../../../src/features/capture/noteEditorSupport";
import {
  CAPTURE_NOTES_PREFIX,
  listDeviceNotes,
  MAX_LOCAL_MEDIA_BYTES_TOTAL,
  putDeviceNote,
  type DeviceNote,
  type NoteFields,
  type RowIdentity,
} from "../../../src/pwa/captureOutbox";
import {
  goTo,
  json,
  listItem,
  makeHarness,
  OWNER,
  renderCapture,
  resetCaptureTest,
  setNavigatorOnline,
  signedIn,
  stubObjectUrls,
  where,
  type Harness,
} from "./harness";

let h: Harness;
beforeEach(async () => {
  await resetCaptureTest();
  h = makeHarness();
});
afterEach(() => {
  __setNoteEngineOptionsForTests(undefined);
  vi.restoreAllMocks();
  setNavigatorOnline(true);
});

const newId = (): RowIdentity => ({ origin: "new", base: null, sessionId: "s" });
const BASE: NoteFields = { title: "Server title", text: "server text", url: null, in_chat: true, pinned: false };
const editId = (id: string, base: NoteFields | null = BASE): RowIdentity => ({
  origin: "edit",
  serverCaptureId: id,
  base,
  sessionId: "s",
});
const cards = (): HTMLElement[] => screen.queryAllByTestId("note-card");
const names = (): string[] => cards().map((c) => c.getAttribute("aria-label") ?? "");

async function seedOwnerless(id: string, text: string): Promise<void> {
  const row: DeviceNote = {
    v: 2,
    local_capture_id: id,
    origin: "new",
    fields: { title: "", text, url: null, in_chat: true, pinned: false },
    base: null,
    attachments: [],
    rev: 1,
    acked_rev: 0,
    created_at: "2026-11-08T00:00:00Z",
    updated_at: "2026-11-08T00:00:00Z",
    status: "idle",
    last_error: null,
  };
  await set(`${CAPTURE_NOTES_PREFIX}meta:${id}`, row);
  await set(`${CAPTURE_NOTES_PREFIX}index`, [id]);
}

describe("the grid", () => {
  it("G1 cards show the title and the body, not a status badge, and there are no capture tabs", async () => {
    h.listItems = [listItem({ id: "n1", title: "Shopping", text: "milk and eggs" })];
    renderCapture(h);
    await signedIn();
    const card = await screen.findByTestId("note-card");
    expect(card.textContent).toContain("Shopping");
    expect(card.textContent).toContain("milk and eggs");
    expect(card.textContent).not.toMatch(/indexed|pending|failed/i);
    for (const tab of ["Compose", "Inbox", "Outbox", "Archive"]) {
      expect(screen.queryByRole("tab", { name: tab })).toBeNull();
    }
    expect(screen.getByRole("heading", { level: 1, name: "Notes" })).toBeInTheDocument();
  });

  it("G2 notes on this device come before server notes and show Not synced", async () => {
    h.listItems = [listItem({ id: "n1", title: "On the server" })];
    await putDeviceNote("dev1", OWNER, { text: "only on device" }, newId());
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(2));
    expect(names()[0]).toMatch(/only on device, not synced/);
    expect(names()[1]).toBe("On the server");
  });

  it("G3 a note out of chat says Not in chat; one catching up says Not in chat yet", async () => {
    h.listItems = [
      listItem({ id: "n1", title: "Off", in_chat: false }),
      listItem({ id: "n2", title: "Behind", recall_state: "catching_up" }),
    ];
    renderCapture(h);
    await signedIn();
    await screen.findAllByTestId("note-card");
    expect(screen.getByTestId("note-mark-not_in_chat")).toBeInTheDocument();
    expect(screen.getByText("Not in chat yet")).toBeInTheDocument();
    expect(names()).toEqual(["Off, not in chat", "Behind, not in chat yet"]);
  });

  it("G5 a card opens its note; a device-only card opens its device route", async () => {
    const user = userEvent.setup();
    h.listItems = [listItem({ id: "n1", title: "Server one" })];
    h.server.seed({ id: "n1", title: "Server one" });
    await putDeviceNote("dev1", OWNER, { text: "device one" }, newId());
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(2));
    await user.click(screen.getByRole("button", { name: /device one/ }));
    await waitFor(() => expect(where()).toBe("/capture/device/dev1"));
    await goTo("/capture");
    await user.click(await screen.findByRole("button", { name: "Server one" }));
    await waitFor(() => expect(where()).toBe("/capture/n1"));
  });

  it("G4 + goes to /capture/new and focuses the keyboard proxy inside the click; the proxy node survives", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture"], { shell: true });
    await signedIn();
    const proxy = screen.getByTestId("keyboard-proxy");
    const focus = vi.spyOn(proxy, "focus");
    await user.click(await screen.findByRole("button", { name: "New note" }));
    expect(focus).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(where()).toBe("/capture/new"));
    expect(screen.getByTestId("keyboard-proxy")).toBe(proxy);
  });

  it("G11 an empty list with nothing on the device says 'No notes yet' with Write a note", async () => {
    const user = userEvent.setup();
    h.listItems = [];
    renderCapture(h);
    await signedIn();
    expect(await screen.findByText("No notes yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Write a note" }));
    await waitFor(() => expect(where()).toBe("/capture/new"));
  });

  it("G12 offline with no list data shows the offline line and the device notes, no endless spinner", async () => {
    await putDeviceNote("dev1", OWNER, { text: "kept here" }, newId());
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await goTo("/capture");
    expect(await screen.findByText("Your notes show here when you're back online.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /kept here, not synced/ })).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: /loading/i })).toBeNull();
    expect(h.listCalls).toEqual([]);
  });

  it("G13 Load more asks for the next page by offset; no request has a limit above 100", async () => {
    const user = userEvent.setup();
    h.listItems = Array.from({ length: 45 }, (_, i) => listItem({ id: `n${i}`, title: `Note ${i}` }));
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(30));
    await user.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(cards()).toHaveLength(45));
    expect(h.listCalls).toEqual(["?limit=30", "?limit=30&offset=30"].map((q) => (q === "?limit=30" ? "?limit=30&offset=0" : q)));
    for (const q of h.listCalls) expect(Number(new URLSearchParams(q).get("limit"))).toBeLessThanOrEqual(100);
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("G14 an empty note's card says Empty note", async () => {
    h.listItems = [listItem({ id: "n1" })];
    renderCapture(h);
    await signedIn();
    expect((await screen.findByTestId("note-card")).textContent).toContain("Empty note");
  });

  it("G15 a note that moved between pages renders once", async () => {
    const user = userEvent.setup();
    const items = Array.from({ length: 40 }, (_, i) => listItem({ id: `n${i}`, title: `Note ${i}` }));
    items[30] = listItem({ id: "n0", title: "Note 0" }); // the first page's first note came back on page 2
    h.listItems = items;
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(30));
    await user.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(cards().length).toBeGreaterThan(30));
    expect(names().filter((n) => n === "Note 0")).toHaveLength(1);
  });
});

describe("the older-notes offer", () => {
  it("G6 three older notes: the banner offers them; Use them in chat answers true and the banner goes", async () => {
    const user = userEvent.setup();
    h.older = 3;
    renderCapture(h);
    await signedIn();
    expect((await screen.findByTestId("older-notes-banner")).textContent).toContain("3 older notes aren't in chat.");
    await user.click(screen.getByRole("button", { name: "Use them in chat" }));
    await waitFor(() => expect(screen.queryByTestId("older-notes-banner")).toBeNull());
    expect(h.olderAnswers).toEqual([true]);
  });

  it("G7 Keep them out answers false and the banner goes", async () => {
    const user = userEvent.setup();
    h.older = 2;
    renderCapture(h);
    await signedIn();
    await user.click(await screen.findByRole("button", { name: "Keep them out" }));
    await waitFor(() => expect(screen.queryByTestId("older-notes-banner")).toBeNull());
    expect(h.olderAnswers).toEqual([false]);
  });

  it("G8 no older notes: no banner", async () => {
    renderCapture(h);
    await signedIn();
    await screen.findByTestId("capture-page");
    await waitFor(() => expect(h.log).toContain("GET /api/v1/captures/older-notes"));
    expect(screen.queryByTestId("older-notes-banner")).toBeNull();
  });
});

describe("notes kept on this device", () => {
  it("G9 ownerless rows are offered with Sync to my account and Discard", async () => {
    const user = userEvent.setup();
    await seedOwnerless("legacy-1", "legacy words");
    renderCapture(h);
    await signedIn();
    const panel = await screen.findByTestId("capture-outbox-legacy-panel");
    expect(panel.textContent).toContain("Saved on this device before an update");
    expect(panel.textContent).toContain("legacy words");
    await user.click(within(panel).getByRole("button", { name: "Sync to my account" }));
    await waitFor(() => expect(h.server.noteByClientId("legacy-1")?.text).toBe("legacy words"));
    await waitFor(() => expect(screen.queryByTestId("capture-outbox-legacy-panel")).toBeNull());
  });

  it("G9 Discard removes an ownerless row after a confirmation", async () => {
    const user = userEvent.setup();
    await seedOwnerless("legacy-2", "throw me away");
    renderCapture(h);
    await signedIn();
    const panel = await screen.findByTestId("capture-outbox-legacy-panel");
    await user.click(within(panel).getByRole("button", { name: "Discard" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(screen.queryByTestId("capture-outbox-legacy-panel")).toBeNull());
    expect(h.server.requests).toEqual([]);
  });

  it("G10 a filled-in link is saved only on a tap, then opens as a new note; the query string is gone", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture?title=A&text=B&url=https%3A%2F%2Fx.example"]);
    await signedIn();
    const save = await screen.findByRole("button", { name: "Save note" });
    await new Promise((r) => setTimeout(r, 300));
    expect(h.server.notes.size).toBe(0);
    expect(await listDeviceNotes(OWNER)).toEqual([]);
    await user.click(save);
    expect(await screen.findByLabelText("Title")).toHaveValue("A");
    expect(screen.getByLabelText("Note")).toHaveValue("B\nhttps://x.example");
    expect(where()).not.toContain("?");
    expect(where()).toMatch(/^\/capture\/(new|device\/)/);
  });

  it("G10a the browser button's words behind the # are offered and leave the address", async () => {
    const user = userEvent.setup();
    renderCapture(h, [`/capture#url=${encodeURIComponent("https://x.example/a?b=1#c")}&title=A&text=${encodeURIComponent("1 + 1 & 中")}`]);
    await signedIn();
    await user.click(await screen.findByRole("button", { name: "Save note" }));
    expect(await screen.findByLabelText("Note")).toHaveValue("1 + 1 & 中\nhttps://x.example/a?b=1#c");
    expect(where()).not.toContain("#");
  });

  it("G10a2 searching the notes keeps the browser button's unsaved words", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture#title=A&text=B"]);
    await signedIn();
    await screen.findByTestId("share-review-item");
    await user.type(screen.getByRole("textbox", { name: "Search your notes" }), "milk");
    await waitFor(() => expect(where()).toBe("/capture?q=milk#title=A&text=B"));
    expect(screen.getByTestId("share-review-item")).toBeInTheDocument();
  });

  it("G10b a shared photo is saved only on a tap, then opens as a note and uploads (LUM-978)", async () => {
    const user = userEvent.setup();
    stubObjectUrls();
    const id = "5f0c1c9e-0000-4000-8000-000000000001";
    await set(`lumogis:share-inbox:${id}`, {
      title: "",
      text: "from the gallery",
      url: "",
      photos: [{ buffer: new Uint8Array([1, 2, 3]).buffer, type: "image/jpeg" }],
      refused: 0,
      owner_user_id: OWNER,
      created_at: "2026-12-22T00:00:00Z",
    });
    renderCapture(h, [`/capture?share=${id}`]);
    await signedIn();
    expect(await screen.findByRole("img", { name: "Shared photo" })).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 300));
    expect(h.server.notes.size).toBe(0);
    await user.click(screen.getByRole("button", { name: "Save note" }));
    expect(await screen.findByLabelText("Note")).toHaveValue("from the gallery");
    await waitFor(() => expect(Array.from(h.server.notes.values())[0]?.attachments).toHaveLength(1));
  });

  it("G10b2 Don't save removes what was sent, share or link", async () => {
    const user = userEvent.setup();
    const id = "5f0c1c9e-0000-4000-8000-000000000002";
    const share = { title: "", text: "planted", url: "", photos: [], refused: 0, owner_user_id: OWNER, created_at: "2026-12-22T00:00:00Z" };
    await set(`lumogis:share-inbox:${id}`, share);
    renderCapture(h, ["/capture?text=also+planted"]);
    await signedIn();
    await waitFor(() => expect(screen.getAllByTestId("share-review-item")).toHaveLength(2));
    await user.click(screen.getAllByRole("button", { name: "Don't save" })[0]!);
    await waitFor(() => expect(screen.getAllByTestId("share-review-item")).toHaveLength(1));
    await user.click(screen.getByRole("button", { name: "Don't save" }));
    await waitFor(() => expect(screen.queryByTestId("share-review")).toBeNull());
    expect(where()).toBe("/capture");
    expect(await get(`lumogis:share-inbox:${id}`)).toBeUndefined();
    expect(h.server.notes.size).toBe(0);
    expect(await listDeviceNotes(OWNER)).toEqual([]);
  });

  it("G10b3 photos that don't fit on the device stay offered", async () => {
    const user = userEvent.setup();
    stubObjectUrls();
    const id = "5f0c1c9e-0000-4000-8000-000000000003";
    const big = { byteLength: MAX_LOCAL_MEDIA_BYTES_TOTAL + 1 } as ArrayBuffer;
    const share = { title: "", text: "", url: "", photos: [{ buffer: big, type: "image/jpeg" }], refused: 0, owner_user_id: OWNER, created_at: "2026-12-22T00:00:00Z" };
    await set(`lumogis:share-inbox:${id}`, share);
    renderCapture(h, [`/capture?share=${id}`]);
    render(<Toaster />);
    await signedIn();
    await user.click(await screen.findByRole("button", { name: "Save note" }));
    expect(await screen.findByText(/no room for these photos/)).toBeInTheDocument();
    expect(screen.getByTestId("share-review-item")).toBeInTheDocument();
    expect(where()).toContain("/capture?share=");
    expect(await get(`lumogis:share-inbox:${id}`)).toBeDefined();
  });

  it("G10c a share that never arrived lands on the notes, without a new note", async () => {
    renderCapture(h, ["/capture?share=missing"]);
    await signedIn();
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(h.server.notes.size).toBe(0);
  });

  it("G10d a filled-in link survives signing in (LUM-978)", async () => {
    const user = userEvent.setup();
    const signIn = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).includes("/auth/login")
        ? json(200, { access_token: "tok", user: { id: OWNER, email: "alice@home.lan", role: "user" } })
        : json(200, { needs_setup: false }),
    );
    h.client.tryRefresh = () => Promise.resolve(false);
    render(
      <MemoryRouter initialEntries={["/capture#url=https%3A%2F%2Fx.example&title=A&text=B"]}>
        <AuthProvider client={h.client}>
          <RequireAuth>
            <Routes>
              <Route path="/capture" element={<CapturePage />} />
              <Route path="/capture/*" element={<NoteEditorPage />} />
            </Routes>
          </RequireAuth>
        </AuthProvider>
      </MemoryRouter>,
    );
    await user.type(await screen.findByLabelText(/email/i), "alice@home.lan");
    await user.type(screen.getByLabelText(/password/i), "a long password");
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    await user.click(await screen.findByRole("button", { name: "Save note" }));
    expect(await screen.findByLabelText("Title")).toHaveValue("A");
    expect(screen.getByLabelText("Note")).toHaveValue("B\nhttps://x.example");
    expect(signIn).toHaveBeenCalled();
  });

  it("G16 a server note with an unsent edit shows the row's text and Not synced, in its accessible name", async () => {
    h.listItems = [listItem({ id: "n1", title: "Server title", text: "server text" })];
    await putDeviceNote("edit-n1", OWNER, { text: "my unsent edit" }, editId("n1"));
    renderCapture(h);
    await signedIn();
    const card = await screen.findByRole("button", { name: /not synced/ });
    expect(card.textContent).toContain("my unsent edit");
    expect(card.textContent).not.toContain("server text");
    expect(card.getAttribute("aria-label")).toBe("Server title, not synced");
    expect(cards()).toHaveLength(1);
  });

  it("G17 a pending row whose server note is on no loaded page, and a partly uploaded new note, show in the device section", async () => {
    h.listItems = [listItem({ id: "n1", title: "On the list" })];
    await putDeviceNote("edit-far", OWNER, { text: "edit of a far note" }, editId("far"));
    await putDeviceNote(
      "half",
      OWNER,
      { text: "created, words not sent" },
      { origin: "new", serverCaptureId: "srv-half", base: { title: "", text: "", url: null, in_chat: true, pinned: false }, sessionId: "s" },
    );
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(3));
    const n = names();
    expect(n[0]).toMatch(/not synced/);
    expect(n[1]).toMatch(/not synced/);
    expect(n[2]).toBe("On the list");
    expect(screen.getByRole("button", { name: /created, words not sent, not synced/ })).toBeInTheDocument();
  });

  it("G18 an edit row whose title equals its base shows the server's new title and the row's text", async () => {
    h.listItems = [listItem({ id: "n1", title: "Renamed on another device", text: "server text" })];
    await putDeviceNote("edit-n1", OWNER, { text: "my edit" }, editId("n1"));
    renderCapture(h);
    await signedIn();
    // Wait for the merged card: the grid draws no card until this device's notes are read.
    const card = await screen.findByRole("button", { name: /not synced/ });
    expect(card.textContent).toContain("Renamed on another device");
    expect(card.textContent).toContain("my edit");
    expect(card.textContent).not.toContain("server text");
    expect(cards()).toHaveLength(1);
  });

  it("G19 two rows for one server note make one card, the pending one", async () => {
    h.listItems = [listItem({ id: "n1", title: "Server title", text: "server text" })];
    await putDeviceNote("edit-n1", OWNER, { text: "first edit" }, editId("n1"));
    await putDeviceNote(
      "other-row",
      OWNER,
      { text: "second edit" },
      { origin: "new", serverCaptureId: "n1", base: BASE, sessionId: "s" },
    );
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()[0]?.textContent ?? "").toMatch(/second edit|first edit/));
    expect(cards()).toHaveLength(1);
  });
});

describe("after a save", () => {
  it("G20 an acknowledged edit of a note on page 2 moves its card to the top once; the grid does not refetch within 30 s", async () => {
    const user = userEvent.setup();
    h.listItems = Array.from({ length: 40 }, (_, i) => listItem({ id: `n${i}`, title: `Note ${i}`, text: `text ${i}` }));
    h.server.seed({ id: "n35", title: "Note 35", text: "text 35" });
    renderCapture(h);
    await signedIn();
    await waitFor(() => expect(cards()).toHaveLength(30));
    await user.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(cards()).toHaveLength(40));
    const before = h.listCalls.length;
    await user.click(screen.getByRole("button", { name: "Note 35" }));
    const body = await screen.findByLabelText("Note");
    await user.type(body, " plus");
    await waitFor(() => expect(h.server.notes.get("n35")!.text).toBe("text 35 plus"));
    await waitFor(() => expect(screen.getByTestId("note-status").textContent).toBe("Saved"));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(cards()).toHaveLength(40));
    expect(names()[0]).toBe("Note 35");
    expect(names().filter((n) => n === "Note 35")).toHaveLength(1);
    expect(cards()[0]!.textContent).toContain("text 35 plus");
    expect(h.listCalls.length).toBe(before);
  });
});

describe("pinned notes and checklists on the grid", () => {
  it("W27 a checklist card shows up to 8 open items and the ticked count; a pinned one says so", async () => {
    const open = Array.from({ length: 10 }, (_v, i) => `- [ ] item ${i + 1}`);
    const done = ["- [x] one", "- [x] two", "- [x] three"];
    h.listItems = [
      listItem({ id: "p", title: "Packing", text: [...open, ...done].join("\n"), pinned: true }),
      listItem({ id: "o", title: "Plain" }),
    ];
    renderCapture(h);
    await signedIn();
    const card = await screen.findByRole("button", { name: "Packing, pinned" });
    expect(card.textContent).toContain("item 8");
    expect(card.textContent).not.toContain("item 9");
    expect(card.textContent).not.toContain("- [");
    expect(card.textContent).toContain("+ 3 ticked items");
    expect(screen.getAllByRole("heading", { level: 2 }).map((n) => n.textContent)).toEqual(["Pinned", "Others"]);
  });

  it("has no section headings when nothing is pinned", async () => {
    h.listItems = [listItem({ id: "o", title: "Plain" })];
    renderCapture(h);
    await signedIn();
    await screen.findByTestId("note-card");
    expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
  });
});
