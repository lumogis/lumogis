// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the quick editor (LUM-977 step 2b, E1–E50): the real device-note store on
// fake-indexeddb, the in-memory capture server, a real router and AuthProvider, and shortened
// debounces (`__setNoteEngineOptionsForTests`). Server answers the fake does not give (a
// recall state, transcripts) are patched into the detail by the harness.

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { get, set } from "idb-keyval";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { hasMemoryOnly } from "../../../src/features/capture/memoryOnlyNotes";
import { GONE_COPY } from "../../../src/features/capture/noteAutosave";
import {
  __setNoteEngineOptionsForTests,
  __setNoteOpenTimeoutForTests,
} from "../../../src/features/capture/noteEditorSupport";
import {
  __setCaptureNotesFaultForTests,
  CAPTURE_NOTES_PREFIX,
  listDeviceNotes,
  putDeviceNote,
  syncDeviceNotes,
  type DeviceNote,
  type NoteFields,
  type RowIdentity,
} from "../../../src/pwa/captureOutbox";
import { installMockMediaRecorder } from "../../helpers/mockMediaRecorder";
import {
  listItem,
  makeHarness,
  OWNER,
  png,
  renderCapture,
  renderThenOffline,
  requestsOf,
  resetCaptureTest,
  setNavigatorOnline,
  signedIn,
  stubObjectUrls,
  waitForStatus,
  where,
  type Harness,
} from "./harness";

const downloads: Array<{ name: string }> = [];
vi.mock("../../../src/lib/downloadBlob", () => ({
  downloadBlob: (_b: Blob, name: string) => {
    downloads.push({ name });
  },
}));

let h: Harness;
beforeEach(async () => {
  downloads.length = 0;
  await resetCaptureTest();
  h = makeHarness();
});
afterEach(() => {
  __setNoteEngineOptionsForTests(undefined);
  __setNoteOpenTimeoutForTests(undefined);
  __setCaptureNotesFaultForTests(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setNavigatorOnline(true);
});

const BASE: NoteFields = { title: "T", text: "server text", url: null, in_chat: true, pinned: false };
const editId = (base: NoteFields | null = BASE, id = "srv-1"): RowIdentity => ({
  origin: "edit",
  serverCaptureId: id,
  base,
  sessionId: "old-session",
});
const seedNote = (over: Record<string, unknown> = {}): void => {
  h.server.seed({ id: "srv-1", title: "T", text: "server text", ...over } as Parameters<Harness["server"]["seed"]>[0]);
};
const rows = (): Promise<DeviceNote[]> => listDeviceNotes(OWNER);
const rowOf = async (id: string): Promise<DeviceNote | undefined> =>
  (await get(`${CAPTURE_NOTES_PREFIX}meta:${id}`)) as DeviceNote | undefined;
const noteBody = (): HTMLTextAreaElement => screen.getByLabelText("Note") as HTMLTextAreaElement;
const openMenu = async (user: ReturnType<typeof userEvent.setup>): Promise<void> => {
  await user.click(await screen.findByRole("button", { name: "Note actions" }));
};
const confirmWith = async (user: ReturnType<typeof userEvent.setup>, label: string): Promise<void> => {
  const dialog = await screen.findByRole("alertdialog");
  await user.click(within(dialog).getByRole("button", { name: label }));
};
const openEditor = async (path = "/capture/srv-1"): Promise<void> => {
  renderCapture(h, [path]);
  await signedIn();
  await screen.findByLabelText("Note");
};

describe("a new note", () => {
  it("E1 title and body have no labels, the body has focus, and there is no Save button", async () => {
    renderCapture(h, ["/capture/new"]);
    const body = await screen.findByLabelText("Note");
    expect(document.querySelectorAll("label")).toHaveLength(0);
    await waitFor(() => expect(body).toHaveFocus());
    expect(screen.getByLabelText("Title")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /save/i })).toBeNull();
  });

  it("E2 typing makes the device URL, then POST {client_id}, PATCH {text}, then the server URL", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await user.type(await screen.findByLabelText("Note"), "buy milk");
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    const posts = requestsOf(h, "POST", /^\/api\/v1\/captures$/);
    expect(posts).toHaveLength(1);
    expect(posts[0]!.bodyKeys).toEqual(["client_id"]);
    await waitForStatus(/^Saved$/);
    expect(h.server.notes.get("srv-1")!.text).toBe("buy milk");
  });

  it("E3 neither URL change remounts: value, focus and later characters survive; no detail GET", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    const body = await screen.findByLabelText("Note");
    await user.type(body, "abc");
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    await user.type(body, "def");
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    await user.type(body, "ghi");
    expect(screen.getByLabelText("Note")).toBe(body);
    expect(body).toHaveValue("abcdefghi");
    expect(body).toHaveFocus();
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("abcdefghi"));
    expect(h.detailCalls).toEqual([]);
  });

  it("E4 Back flushes and navigates within 3 s with the server hanging; the card turns Not synced once the send ends", async () => {
    const user = userEvent.setup();
    const hold = h.server.hold((r) => r.method === "POST" && r.path === "/api/v1/captures");
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await user.type(await screen.findByLabelText("Note"), "slow note");
    await hold.reached;
    const t0 = Date.now();
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"), { timeout: 4500 });
    expect(Date.now() - t0).toBeLessThan(4500);
    await screen.findByTestId("note-card");
    h.server.failNext({ type: "network" }, 1);
    hold.release();
    await waitFor(() => expect(screen.getByRole("button", { name: /slow note, not synced/i })).toBeInTheDocument());
  }, 15000);

  it("E5 Back from a new note with nothing typed sends nothing and leaves no row", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(h.server.requests).toEqual([]);
    expect(await rows()).toEqual([]);
  });

  it("E7 a new note emptied again in the same session is deleted on Back; an older note emptied is not", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    const body = await screen.findByLabelText("Note");
    await user.type(body, "x");
    await waitForStatus(/^Saved$/);
    await user.clear(body);
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(h.server.notes.size).toBe(0), { timeout: 4000 });
    expect(requestsOf(h, "DELETE", /captures\/srv-1$/)).toHaveLength(1);
  });

  it("E7 an older note emptied is not deleted", async () => {
    seedNote({ text: "old words", title: "" });
    const user = userEvent.setup();
    await openEditor();
    await user.clear(noteBody());
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"));
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBeNull());
    await new Promise((r) => setTimeout(r, 200));
    expect(requestsOf(h, "DELETE", /captures/)).toEqual([]);
    expect(h.server.notes.has("srv-1")).toBe(true);
  });

  it("E50 Back on a new note emptied again with the server hanging shows the grid within 3 s; no DELETE, the card stays", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    const body = await screen.findByLabelText("Note");
    await user.type(body, "x");
    await waitForStatus(/^Saved$/);
    h.server.failNext({ type: "hang" }, 3, (r) => r.method === "PATCH");
    await user.clear(body);
    await new Promise((r) => setTimeout(r, 150)); // the local debounce writes the emptied row
    const t0 = Date.now();
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"), { timeout: 4500 });
    expect(Date.now() - t0).toBeLessThan(4500);
    expect(requestsOf(h, "DELETE", /captures/)).toEqual([]);
    expect(h.server.notes.has("srv-1")).toBe(true);
    await screen.findByTestId("note-card");
  }, 15000);
});

describe("opening a note", () => {
  it("E6 Back on a deep-linked note goes to /capture", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"));
  });

  it("E8 a server note opened offline is read-only from the cache; with no cache it isn't available offline", async () => {
    seedNote();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    await screen.findByDisplayValue("server text");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await screen.findByTestId("note-card");
    setNavigatorOnline(false);
    await user.click(screen.getByTestId("note-card"));
    const readOnlyBody = await screen.findByLabelText("Note");
    expect(readOnlyBody).toHaveAttribute("readonly");
    expect(readOnlyBody).toHaveValue("server text");
    expect(screen.getByTestId("note-status").textContent).toMatch(/offline/i);
    expect(screen.getByRole("button", { name: "Photos" })).toBeDisabled();
    expect(screen.getByText("Needs a connection.")).toBeInTheDocument();
  });

  it("E8 with no cached detail and no edit row: 'This note isn't available offline.'", async () => {
    seedNote();
    h.listItems = [];
    await renderThenOffline(h, ["/capture"], { goto: "/capture/srv-1" });
    expect(await screen.findByText("This note isn't available offline.")).toBeInTheDocument();
  });

  it("E10 a server note with an edit row shows the row's changed fields over a fresh GET and uploads only those", async () => {
    seedNote();
    await putDeviceNote("edit-srv-1", OWNER, { text: "my edit" }, editId());
    h.server.notes.get("srv-1")!.title = "T2"; // another device renamed it meanwhile
    const user = userEvent.setup();
    await openEditor();
    expect(noteBody()).toHaveValue("my edit");
    expect(screen.getByLabelText("Title")).toHaveValue("T2");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(requestsOf(h, "PATCH", /srv-1$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /srv-1$/)[0]!.bodyKeys).toEqual(["text"]);
    expect(h.server.notes.get("srv-1")!.title).toBe("T2");
    expect(h.server.notes.get("srv-1")!.text).toBe("my edit");
  });

  it("E41 a server note with an edit row opened offline with no cached detail shows the row's fields, read-only", async () => {
    seedNote();
    await putDeviceNote("edit-srv-1", OWNER, { text: "unsent words" }, editId());
    h.listItems = [];
    await renderThenOffline(h, ["/capture"], { goto: "/capture/srv-1" });
    const body = await screen.findByLabelText("Note");
    expect(body).toHaveValue("unsent words");
    expect(body).toHaveAttribute("readonly");
    expect(screen.getByTestId("note-pending-notice").textContent).toBe("Your changes upload when you're back online.");
  });

  it("E46 a failed fresh read (network, then 502) opens read-only from the cached list item; Try again opens it editable", async () => {
    seedNote({ text: "from the list" });
    const user = userEvent.setup();
    for (const failure of [{ type: "network" as const }, { type: "status" as const, status: 502 }]) {
      const view = renderCapture(h, ["/capture"]);
      await signedIn();
      const card = await screen.findByTestId("note-card");
      h.server.failNext(failure, 1, (r) => r.method === "GET" && /captures\/srv-1$/.test(r.path));
      await user.click(card);
      const body = await screen.findByLabelText("Note");
      expect(body).toHaveAttribute("readonly");
      expect(body).toHaveValue("from the list");
      expect(screen.getByTestId("note-status").textContent).toBe("Can't reach your server right now.");
      await user.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(screen.getByLabelText("Note")).not.toHaveAttribute("readonly"));
      view.unmount();
    }
  });

  it("E47 a read that never answers gives the read-only view after the open timeout", async () => {
    seedNote({ text: "from the list" });
    const user = userEvent.setup();
    renderCapture(h, ["/capture"]);
    await signedIn();
    const card = await screen.findByTestId("note-card");
    __setNoteOpenTimeoutForTests(150);
    h.server.failNext({ type: "hang" }, 1, (r) => r.method === "GET" && /captures\/srv-1$/.test(r.path));
    await user.click(card);
    expect(await screen.findByText("Can't reach your server right now.")).toBeInTheDocument();
    expect(screen.getByLabelText("Note")).toHaveAttribute("readonly");
  });

  it("E48 a 404 with no edit row says the note was deleted and drops its card; with unsent text it offers Save as a new note", async () => {
    seedNote({ text: "going away" });
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture"]);
    await signedIn();
    const card = await screen.findByTestId("note-card");
    h.server.notes.delete("srv-1");
    await user.click(card);
    expect(await screen.findByText("This note was deleted.")).toBeInTheDocument();
    await user.click(screen.getAllByRole("link", { name: "Back to notes" })[0]!);
    await waitFor(() => expect(where()).toBe("/capture"));
    await waitFor(() => expect(screen.queryByTestId("note-card")).toBeNull());
    view.unmount();

    seedNote({ text: "kept here" });
    await putDeviceNote("edit-srv-1", OWNER, { text: "unsent text" }, editId({ ...BASE, text: "kept here" }));
    h.server.notes.delete("srv-1");
    renderCapture(h, ["/capture/srv-1"]);
    await screen.findByRole("button", { name: "Save as a new note" });
    expect(screen.getByRole("button", { name: "Discard" })).toBeInTheDocument();
  });

  it("E49 a note opened offline that is in the cached list shows its title and text read-only with the media notice", async () => {
    h.listItems = [listItem({ id: "srv-5", title: "Listed", text: "listed text", attachment_count: 2 })];
    const user = userEvent.setup();
    renderCapture(h, ["/capture"]);
    await signedIn();
    const card = await screen.findByTestId("note-card");
    setNavigatorOnline(false);
    await user.click(card);
    expect(await screen.findByDisplayValue("Listed")).toHaveAttribute("readonly");
    expect(screen.getByLabelText("Note")).toHaveValue("listed text");
    expect(screen.getByText("Photos and recordings show when you're back online.")).toBeInTheDocument();
  });

  it("E31 a device URL whose row has a server id, or left a moved record, goes to the note; a discarded row is gone", async () => {
    seedNote();
    await putDeviceNote(
      "loc1",
      OWNER,
      { text: "kept" },
      { origin: "new", serverCaptureId: "srv-1", base: BASE, sessionId: "s" },
    );
    const view = renderCapture(h, ["/capture/device/loc1"]);
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    view.unmount();

    const { set } = await import("idb-keyval");
    await set(`${CAPTURE_NOTES_PREFIX}moved:loc2`, { server_capture_id: "srv-1", at: new Date().toISOString() });
    const view2 = renderCapture(h, ["/capture/device/loc2"]);
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    view2.unmount();

    renderCapture(h, ["/capture/device/never-existed"]);
    expect(await screen.findByText("This note is gone.")).toBeInTheDocument();
  });
});

describe("saving, offline and other senders", () => {
  it("E9 a dropped connection mid-edit keeps the note editable and on the device; reconnecting saves", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    setNavigatorOnline(false);
    await user.type(noteBody(), " more");
    await waitForStatus(/Saved on this device/);
    expect(h.server.notes.get("srv-1")!.text).toBe("server text");
    await waitFor(async () => expect((await rows())[0]?.fields.text).toBe("server text more"));
    setNavigatorOnline(true);
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("server text more"));
    await waitForStatus(/^Saved$/);
  });

  it("E30 an offline new note writes the row with no network call; Back shows the card Not synced", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await user.type(await screen.findByLabelText("Note"), "offline words");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await waitFor(async () => expect((await rows())[0]?.attachments).toHaveLength(1));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(h.server.requests).toEqual([]);
    expect(await screen.findByRole("button", { name: /offline words, not synced/i })).toBeInTheDocument();
    expect((await rows())[0]!.attachments[0]!.mime_type).toBe("image/png");
  });

  it("E32 a note an other tab uploads meanwhile keeps its text, moves to the server URL and saves with PATCH only", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await user.type(await screen.findByLabelText("Note"), "abc");
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    const localId = where().split("/").pop()!;
    setNavigatorOnline(true);
    // "another tab": a sender that is not this editor's engine (an onlyIds run, as the protocol allows)
    await act(async () => {
      await syncDeviceNotes(h.client, OWNER, { onlyIds: [localId] });
    });
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    expect(noteBody()).toHaveValue("abc");
    await user.type(noteBody(), "d");
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("abcd"));
    expect(requestsOf(h, "POST", /^\/api\/v1\/captures$/)).toHaveLength(1);
  });

  it("E33 a member change while a new note has unsent text: unmount sends nothing; the row keeps the first owner", async () => {
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await user.type(await screen.findByLabelText("Note"), "secret");
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    const localId = where().split("/").pop()!;
    await waitFor(async () => expect((await rowOf(localId))?.fields.text).toBe("secret"));
    h.client.setSessionUserId("u2");
    setNavigatorOnline(true);
    view.unmount();
    await new Promise((r) => setTimeout(r, 150));
    expect(h.server.requests).toEqual([]);
    expect((await rowOf(localId))!.owner_user_id).toBe(OWNER);
  });

  it("E34 a 404 on save offers Save as a new note, which re-keys the editor to a new note with the text", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    h.server.notes.delete("srv-1");
    await user.type(noteBody(), " more");
    await waitFor(() => expect(screen.getByTestId("note-status").textContent).toBe(GONE_COPY));
    await user.click(screen.getByRole("button", { name: "Save as a new note" }));
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    await waitFor(() => expect(noteBody().value).toContain("more"));
  });

  it("E39 a share opens the device URL with the seed cleared from route state, creates one row, also under StrictMode", async () => {
    const seed = { title: "A", text: "B\nhttps://x.example" };
    renderCapture(h, [{ pathname: "/capture/new", state: { seed } }], { strict: true });
    await signedIn();
    setNavigatorOnline(false);
    await waitFor(() => expect(where()).toMatch(/^\/capture\/device\//));
    expect(screen.getByLabelText("Title")).toHaveValue("A");
    expect(noteBody()).toHaveValue("B\nhttps://x.example");
    const state = JSON.parse(screen.getByTestId("location").getAttribute("data-state") ?? "null") as Record<string, unknown>;
    expect(state).not.toHaveProperty("seed");
    expect(await rows()).toHaveLength(1);
    const path = where();
    const view = renderCapture(h, [path]);
    await waitFor(() => expect(screen.getAllByLabelText("Note").length).toBeGreaterThan(0));
    expect(await rows()).toHaveLength(1);
    view.unmount();
  });

  it("E37 reopen without a reload shows the latest saved text, and the next edit keeps it", async () => {
    seedNote({ text: "line one" });
    const user = userEvent.setup();
    renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    await screen.findByDisplayValue("line one");
    await user.type(noteBody(), "\nline two");
    await waitForStatus(/^Saved$/);
    await user.click(screen.getByRole("button", { name: "Back" }));
    await user.click(await screen.findByTestId("note-card"));
    await waitFor(() => expect(noteBody()).toHaveValue("line one\nline two"));
    await user.type(noteBody(), "\nline three");
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("line one\nline two\nline three"));
  });
});

describe("links, tags and the chat switch", () => {
  it("E11 links in the body show as chips with their host; a javascript: link does not", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await user.type(await screen.findByLabelText("Note"), "see https://a.example/x and javascript:alert(1) now");
    const chips = await screen.findAllByTestId("note-link");
    expect(chips.map((c) => c.textContent)).toEqual(["a.example"]);
    expect(chips[0]).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("E12 a note with a url shows it as a chip; Remove link sends {url: null}", async () => {
    seedNote({ url: "https://u.example/p" });
    const user = userEvent.setup();
    await openEditor();
    expect(await screen.findByText("u.example")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove link" }));
    await waitFor(() => expect(requestsOf(h, "PATCH", /srv-1$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /srv-1$/)[0]!.body).toEqual({ url: null });
  });

  it("E13 tags show as chips with no input", async () => {
    seedNote({ tags: ["alpha", "beta"] });
    await openEditor();
    expect(await screen.findByText("alpha")).toBeInTheDocument();
    expect(screen.getByText("beta")).toBeInTheDocument();
    expect(screen.getAllByRole("textbox")).toHaveLength(2); // title and body only
  });

  it("E14 Use in chat off sends {in_chat: false} through the engine; a failing PATCH leaves it off and Not synced", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    await user.click(screen.getByRole("switch", { name: "Use in chat" }));
    await waitFor(() => expect(requestsOf(h, "PATCH", /srv-1$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /srv-1$/)[0]!.body).toEqual({ in_chat: false });
    expect(screen.getByTestId("note-chat-helper").textContent).toMatch(/^Chat won't draw on this note\./);
    await waitForStatus(/^Saved$/);
  });

  it("E14 a failing save keeps the switch off and the note pending", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    h.server.failNext({ type: "status", status: 403, body: { detail: "no" } }, 1, (r) => r.method === "PATCH");
    await user.click(screen.getByRole("switch", { name: "Use in chat" }));
    await waitFor(() => expect(screen.getByTestId("note-status").textContent).not.toBe(""));
    expect(screen.getByRole("switch", { name: "Use in chat" })).toHaveAttribute("aria-checked", "false");
    expect((await rows())[0]!.fields.in_chat).toBe(false);
  });

  it("E15 catching up shows 'Not in chat yet'", async () => {
    seedNote();
    h.detailPatch["srv-1"] = { recall_state: "catching_up" };
    await openEditor();
    await waitFor(() => expect(screen.getByTestId("note-chat-helper").textContent).toMatch(/^Not in chat yet/));
  });

  it("E16 on a device note the switch is enabled and off is stored in the row", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await user.type(await screen.findByLabelText("Note"), "words");
    const sw = screen.getByRole("switch", { name: "Use in chat" });
    expect(sw).toBeEnabled();
    await user.click(sw);
    await waitFor(async () => expect((await rows())[0]?.fields.in_chat).toBe(false));
  });
});

describe("photos and recordings", () => {
  it("E17 a photo on an empty new note goes to the row first; the thumbnail shows before the upload; create and upload follow", async () => {
    const urls = stubObjectUrls();
    const hold = h.server.hold((r) => r.method === "POST" && r.path === "/api/v1/captures");
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await hold.reached;
    expect((await rows())[0]!.attachments).toHaveLength(1);
    expect(await screen.findByAltText("Photo")).toBeInTheDocument();
    expect(urls.created.length).toBeGreaterThan(0);
    hold.release();
    await waitFor(() => expect(requestsOf(h, "POST", /attachments$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /./)).toEqual([]);
  });

  it("E18 an uploaded photo's thumbnail comes from the attachment fetch as an object URL; unmount revokes it", async () => {
    const urls = stubObjectUrls();
    seedNote({ attachments: [{ id: "att-1", client_attachment_id: "c1", mime: "image/png", size: 3, kind: "image" }] });
    const view = renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    expect(await screen.findByAltText("Photo")).toBeInTheDocument();
    expect(h.log).toContain("GET /api/v1/captures/srv-1/attachments/att-1");
    const made = [...urls.created];
    expect(made.length).toBeGreaterThan(0); // VERIFY-PLAN: the check below is vacuous on an empty list
    view.unmount();
    expect(made.every((u) => urls.revoked.includes(u))).toBe(true);
  });

  it("E19 removing an uploaded photo confirms then DELETEs it; removing a pending one only edits the row", async () => {
    stubObjectUrls();
    seedNote({ attachments: [{ id: "att-1", client_attachment_id: "c1", mime: "image/png", size: 3, kind: "image" }] });
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    await confirmWith(user, "Remove");
    await waitFor(() => expect(requestsOf(h, "DELETE", /attachments\/att-1$/)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByAltText("Photo")).toBeNull());
    view.unmount();

    h.server.requests.length = 0;
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await screen.findByLabelText("Note");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    await confirmWith(user, "Remove");
    await waitFor(async () => expect((await rows())[0]?.attachments ?? []).toHaveLength(0));
    expect(h.server.requests).toEqual([]);
  });

  it("E20 a recording is stored as audio/webm without the codec, uploaded with a client_attachment_id, then 'Transcribing…'", async () => {
    stubObjectUrls();
    installMockMediaRecorder();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(requestsOf(h, "POST", /attachments$/)).toHaveLength(1));
    const up = requestsOf(h, "POST", /attachments$/)[0]!;
    expect(up.partType).toBe("audio/webm");
    expect(up.clientAttachmentId).toBeTruthy();
    expect(await screen.findByText("Transcribing…")).toBeInTheDocument();
  });

  it("E21 a complete transcript shows its text under the recording", async () => {
    seedNote({ attachments: [{ id: "att-1", client_attachment_id: "c1", mime: "audio/webm", size: 3, kind: "audio" }] });
    h.detailPatch["srv-1"] = {
      transcripts: [
        { id: "t1", attachment_id: "att-1", transcript_status: "complete", transcript_text: "hello there", transcript_provenance: "server_stt", created_at: "2026-12-08T10:00:00Z" },
      ],
    };
    await openEditor();
    expect(await screen.findByText("hello there")).toBeInTheDocument();
  });

  it("E22 a failed transcript shows 'Transcription failed' and Transcribe asks the server", async () => {
    seedNote({ attachments: [{ id: "att-1", client_attachment_id: "c1", mime: "audio/webm", size: 3, kind: "audio" }] });
    h.detailPatch["srv-1"] = {
      transcripts: [
        { id: "t1", attachment_id: "att-1", transcript_status: "failed", transcript_provenance: "server_stt", created_at: "2026-12-08T10:00:00Z" },
      ],
    };
    const user = userEvent.setup();
    await openEditor();
    expect(await screen.findByText(/Transcription failed/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Transcribe" }));
    await waitFor(() => expect(h.transcribed).toEqual(["att-1"]));
  });

  it("E23 a recording with no transcript row says 'No transcript yet' with Transcribe; the poll window ends the same way", async () => {
    stubObjectUrls();
    seedNote({ attachments: [{ id: "att-1", client_attachment_id: "c1", mime: "audio/webm", size: 3, kind: "audio" }] });
    await openEditor();
    expect(await screen.findByText(/No transcript yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Transcribe" })).toBeEnabled();
    expect(screen.queryByText("Transcribing…")).toBeNull();
  });

  it("E23 a recording uploaded in this session shows 'Transcribing…' for three minutes, then 'No transcript yet'", async () => {
    stubObjectUrls();
    installMockMediaRecorder();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await screen.findByText("Transcribing…");
    vi.useFakeTimers({ toFake: ["Date"], now: Date.now() + 4 * 60_000 });
    fireEvent.change(noteBody(), { target: { value: "more" } });
    await waitFor(() => expect(screen.getByText(/No transcript yet/)).toBeInTheDocument());
  });

  it("E24 without a recorder, Voice opens the audio file picker; a picked x-m4a is stored as audio/mp4; ogg is refused", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await screen.findByLabelText("Note");
    const input = screen.getByTestId("note-audio-input");
    const click = vi.spyOn(input, "click");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    expect(click).toHaveBeenCalled();
    expect(screen.getByTestId("voice-fallback-reason").textContent).toMatch(/audio file/i);
    await user.upload(input, new File([new Uint8Array(4)], "a.m4a", { type: "audio/x-m4a" }));
    await waitFor(async () => expect((await rows())[0]?.attachments[0]?.mime_type).toBe("audio/mp4"));
    await user.upload(input, new File([new Uint8Array(4)], "a.ogg", { type: "audio/ogg" }));
    expect((await screen.findByTestId("note-media-error")).textContent).toBe(
      "This audio type can't be added. Use WebM, M4A, MP3 or WAV.",
    );
  });

  it("E24 on plain HTTP the fallback explains the secure connection", async () => {
    installMockMediaRecorder();
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: false });
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    expect((await screen.findByTestId("voice-fallback-reason")).textContent).toMatch(/secure \(HTTPS\)/);
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: true });
  });

  it("E25 Back while recording asks first; Keep stores the recording, Discard stores nothing; the microphone is released", async () => {
    const rec = installMockMediaRecorder();
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await confirmWith(user, "Keep");
    await waitFor(() => expect(where()).toBe("/capture"));
    const kept = await rows();
    expect(kept).toHaveLength(1);
    expect(kept[0]!.attachments[0]).toMatchObject({ kind: "audio", mime_type: "audio/webm" });
    expect(rec.trackStops[0]).toHaveBeenCalled();
    view.unmount();

    const rec2 = installMockMediaRecorder();
    setNavigatorOnline(true);
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await confirmWith(user, "Discard");
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(await rows()).toHaveLength(1); // only the first, kept one
    expect(rec2.trackStops[0]).toHaveBeenCalled();
  });

  it("E26 a recording whose upload fails with a 5xx stays in the row and plays from its Blob; the card is Not synced", async () => {
    stubObjectUrls();
    installMockMediaRecorder();
    const user = userEvent.setup();
    h.server.failNext({ type: "status", status: 500 }, 1, (r) => /attachments$/.test(r.path));
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(requestsOf(h, "POST", /attachments$/)).toHaveLength(1));
    await waitFor(async () => expect((await rows())[0]?.attachments[0]?.state).toBe("pending"));
    await user.click(await screen.findByRole("button", { name: "Play recording" }));
    expect(await screen.findByTestId("note-audio")).toBeInTheDocument();
  });

  it("E27 a 415 on a photo shows its copy and Remove; the words are saved", async () => {
    stubObjectUrls();
    const user = userEvent.setup();
    h.server.failNext({ type: "status", status: 415, body: { detail: { error: "mime_type_not_allowed" } } }, 1, (r) => /attachments$/.test(r.path));
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await user.type(await screen.findByLabelText("Note"), "words kept");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    expect(await screen.findByText("This file type is not allowed.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove photo" })).toBeInTheDocument();
    await waitFor(() => expect(h.server.notes.get("srv-1")?.text).toBe("words kept"));
    await waitForStatus(/Saved\. A photo or recording couldn't be added\./);
  });

  it("E36 a recording reaching 20 minutes stops by itself with the notice", async () => {
    installMockMediaRecorder();
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20 * 60 * 1000 + 1000);
    });
    vi.useRealTimers();
    expect(await screen.findByText("Recording stopped at 20 minutes.")).toBeInTheDocument();
    expect(screen.queryByTestId("recording-status")).toBeNull();
  });

  it("E38 after a photo's upload the thumbnail is still shown, from its server id, also after the URL swap", async () => {
    stubObjectUrls();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await waitFor(() => expect(where()).toBe("/capture/srv-1"));
    await waitForStatus(/^Saved/);
    expect(await screen.findByAltText("Photo")).toBeInTheDocument();
    await waitFor(() => expect(h.log.some((l) => /GET .*attachments\/att-/.test(l))).toBe(true));
    expect(screen.getByAltText("Photo")).toBeInTheDocument();
  });

  it("E42 leaving while recording keeps the recording in the row under the editor's owner", async () => {
    installMockMediaRecorder();
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    view.unmount();
    await waitFor(async () => expect((await rows())[0]?.attachments[0]).toMatchObject({ kind: "audio", state: "pending" }));
    expect((await rows())[0]!.owner_user_id).toBe(OWNER);
  });

  it("E43 a recording the device store refuses is held in memory with Download and Discard; beforeunload is on until one is chosen", async () => {
    installMockMediaRecorder();
    __setCaptureNotesFaultForTests((label) => {
      if (label === "add-attachment") throw new Error("quota");
    });
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    const item = await screen.findByTestId("note-memory-item");
    expect(item.textContent).toMatch(/Not kept on this device:/);
    const warn = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(warn);
    expect(warn.defaultPrevented).toBe(true);
    await user.click(within(item).getByRole("button", { name: "Download" }));
    expect(downloads).toHaveLength(1);
    await user.click(within(item).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(screen.queryByTestId("note-memory-item")).toBeNull());
    const after = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(false);
  });
});

describe("delete, discard and the menu", () => {
  it("E28 Delete note names the household effect, DELETEs, returns to the grid and sends no PATCH after", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    await openMenu(user);
    await user.click(await screen.findByRole("menuitem", { name: /Delete note/ }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toMatch(/also for anyone you shared it with/);
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(requestsOf(h, "DELETE", /srv-1$/)).toHaveLength(1);
    expect(h.server.notes.size).toBe(0);
    const lastDelete = h.server.requests.map((r) => r.method).lastIndexOf("DELETE");
    expect(h.server.requests.slice(lastDelete + 1).filter((r) => r.method === "PATCH")).toEqual([]);
    await waitFor(() => expect(screen.queryByTestId("note-card")).toBeNull());
  });

  it("E29 a delete that answers 503 shows the delete copy, keeps the note and enables the inputs", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    h.server.failNext({ type: "status", status: 503, body: { detail: { error: "note_delete_unavailable" } } }, 1, (r) => r.method === "DELETE");
    await openMenu(user);
    await user.click(await screen.findByRole("menuitem", { name: /Delete note/ }));
    await confirmWith(user, "Delete");
    expect(await screen.findByText(/Couldn't delete this note just now/)).toBeInTheDocument();
    expect(noteBody()).toBeEnabled();
    expect(h.server.notes.has("srv-1")).toBe(true);
  });

  it("E40 after a refused delete a typed word is written to the row and uploaded", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    h.server.failNext({ type: "status", status: 503, body: { detail: { error: "note_delete_unavailable" } } }, 1, (r) => r.method === "DELETE");
    await openMenu(user);
    await user.click(await screen.findByRole("menuitem", { name: /Delete note/ }));
    await confirmWith(user, "Delete");
    await screen.findByText(/Couldn't delete this note just now/);
    await user.type(noteBody(), " plus");
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("server text plus"));
  });

  it("E44 a note only on this device has Delete note only, which removes the row without a request; an edit with unsent changes also offers Discard", async () => {
    const user = userEvent.setup();
    const view = renderCapture(h, ["/capture/new"]);
    await signedIn();
    setNavigatorOnline(false);
    await user.type(await screen.findByLabelText("Note"), "device only");
    await waitFor(async () => expect(await rows()).toHaveLength(1));
    await openMenu(user);
    expect(await screen.findByRole("menuitem", { name: /Delete note/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Discard changes/ })).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: /Delete note/ }));
    await confirmWith(user, "Delete");
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(await rows()).toEqual([]);
    expect(h.server.requests).toEqual([]);
    view.unmount();

    setNavigatorOnline(true);
    seedNote();
    await putDeviceNote("edit-srv-1", OWNER, { text: "unsent" }, editId());
    renderCapture(h, ["/capture/srv-1"]);
    await screen.findByLabelText("Note");
    await openMenu(user);
    expect(await screen.findByRole("menuitem", { name: /Delete note/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Discard changes on this device/ })).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: /Discard changes on this device/ }));
    await confirmWith(user, "Discard");
    await waitFor(() => expect(where()).toBe("/capture"));
    expect(await rowOf("edit-srv-1")).toBeUndefined();
    expect(h.server.notes.get("srv-1")!.text).toBe("server text");
  });

  it("E45 offline, Delete, Transcribe and removing an uploaded photo are disabled with 'Needs a connection.'; going online fires nothing", async () => {
    stubObjectUrls();
    seedNote({
      attachments: [
        { id: "att-1", client_attachment_id: "c1", mime: "image/png", size: 3, kind: "image" },
        { id: "att-2", client_attachment_id: "c2", mime: "audio/webm", size: 3, kind: "audio" },
      ],
    });
    const user = userEvent.setup();
    await openEditor();
    await screen.findByAltText("Photo");
    setNavigatorOnline(false);
    await openMenu(user);
    const del = await screen.findByRole("menuitem", { name: /Delete note/ });
    expect(del).toHaveAttribute("aria-disabled", "true");
    expect(del.textContent).toMatch(/Needs a connection\./);
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Transcribe" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Remove photo" })).toBeDisabled();
    expect(screen.getAllByText("Needs a connection.").length).toBeGreaterThan(0);
    const before = h.log.length;
    setNavigatorOnline(true);
    await new Promise((r) => setTimeout(r, 150));
    expect(h.log.slice(before).filter((l) => /^(DELETE|POST)/.test(l))).toEqual([]);
  });
});

describe("chrome", () => {
  it("E35 the phone tab bar is not rendered on /capture/new and is on /capture", async () => {
    const view = renderCapture(h, ["/capture/new"], { shell: true });
    await screen.findByLabelText("Note");
    expect(document.querySelector(".lumogis-shell__bottom")).toBeNull();
    view.unmount();
    renderCapture(h, ["/capture"], { shell: true });
    await screen.findByTestId("capture-page");
    expect(document.querySelector(".lumogis-shell__bottom")).not.toBeNull();
  });

  it("E51 in chat, the hint says Chat can draw on this note; the (i) beside Use in chat gives an example", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    expect(screen.getByTestId("note-chat-helper").textContent).toBe("Chat can draw on this note.");
    await user.click(screen.getByRole("button", { name: "About Use in chat" }));
    expect(await screen.findByText(/For example, ask/)).toBeInTheDocument();
  });

  it("E52 one frame holds the note and its controls, and the controls follow the text", async () => {
    seedNote();
    await openEditor();
    const frame = screen.getByTestId("note-frame");
    const inOrder = [
      screen.getByLabelText("Title"),
      noteBody(),
      screen.getByRole("switch", { name: "Use in chat" }),
      screen.getByRole("button", { name: "Checklist" }),
    ];
    for (const el of inOrder) expect(frame).toContainElement(el);
    for (let i = 1; i < inOrder.length; i += 1) {
      // DOCUMENT_POSITION_FOLLOWING: each control comes after the one before it.
      expect(inOrder[i - 1]!.compareDocumentPosition(inOrder[i]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    // Nothing pushes the controls to the bottom of the window any more.
    expect(screen.getByTestId("note-editor").className).not.toMatch(/min-h-\[70vh\]/);
    expect(screen.getByTestId("note-chat-switch").parentElement!.className).not.toMatch(/mt-auto/);
  });
});

describe("checklists and pinning (step 3)", () => {
  const listInputs = (): HTMLInputElement[] =>
    screen.queryAllByRole("textbox", { name: "List item" }) as HTMLInputElement[];
  const checklistButton = (): HTMLElement => screen.getByRole("button", { name: "Checklist" });

  it("W12 Checklist is the bar's first button and turns each line into an item", async () => {
    seedNote({ text: "a\nb" });
    const user = userEvent.setup();
    await openEditor();
    const bar = screen.getByTestId("note-bar");
    expect(within(bar).getAllByRole("button")[0]).toHaveAccessibleName("Checklist");
    await user.click(checklistButton());
    expect(listInputs().map((i) => i.value)).toEqual(["a", "b"]);
    expect(checklistButton()).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("- [ ] a\n- [ ] b"));
  });

  it("W13 Hide checkboxes turns the list back into lines", async () => {
    seedNote({ text: "- [x] a\n- [ ] b" });
    const user = userEvent.setup();
    renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    await screen.findByTestId("checklist");
    await openMenu(user);
    await user.click(await screen.findByRole("menuitem", { name: "Hide checkboxes" }));
    expect(noteBody().value).toBe("a\nb");
    await waitFor(() => expect(h.server.notes.get("srv-1")!.text).toBe("a\nb"));
  });

  it("W14 an empty new list holds before its first item and leaves no row", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(checklistButton());
    expect(listInputs()).toHaveLength(1);
    await user.type(listInputs()[0]!, "{Enter}");
    expect(listInputs()).toHaveLength(2);
    await new Promise((r) => setTimeout(r, 120));
    expect(await rows()).toEqual([]);
    expect(requestsOf(h, "POST", /captures$/)).toEqual([]);

    await user.type(listInputs()[1]!, "m");
    await waitFor(() => expect(h.server.notes.get("srv-1")?.text).toBe("- [ ] m"));
  });

  it("W14 a list closed with only blank items is not created", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(checklistButton());
    await user.type(listInputs()[0]!, "{Enter}");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(where()).toBe("/capture"));
    await new Promise((r) => setTimeout(r, 120));
    expect(await rows()).toEqual([]);
    expect(requestsOf(h, "POST", /captures$/)).toEqual([]);
  });

  it("refuses to turn a note too long for the marks into a list", async () => {
    seedNote({ text: "x".repeat(31_998) });
    const user = userEvent.setup();
    await openEditor();
    await user.click(checklistButton());
    expect(screen.getByText("This note is too long to turn into a checklist.")).toBeInTheDocument();
    expect(screen.queryByTestId("checklist")).toBeNull();
  });

  it("W15 the pin button pins at once and sends only the pin; editing keeps it", async () => {
    seedNote();
    const user = userEvent.setup();
    await openEditor();
    const pin = screen.getByRole("button", { name: "Pin" });
    expect(pin).toHaveAttribute("aria-pressed", "false");
    await user.click(pin);
    expect(screen.getByRole("button", { name: "Unpin" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(requestsOf(h, "PATCH", /srv-1$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /srv-1$/)[0]!.body).toEqual({ pinned: true });
    await waitForStatus(/^Saved$/);
  });

  it("W19 editing a note that is already pinned sends no pin", async () => {
    seedNote({ pinned: true });
    const user = userEvent.setup();
    await openEditor();
    expect(screen.getByRole("button", { name: "Unpin" })).toHaveAttribute("aria-pressed", "true");
    await user.type(noteBody(), "!");
    await waitFor(() => expect(requestsOf(h, "PATCH", /srv-1$/)).toHaveLength(1));
    expect(requestsOf(h, "PATCH", /srv-1$/)[0]!.bodyKeys).toEqual(["text"]);
    expect(h.server.notes.get("srv-1")!.pinned).toBe(true);
  });

  it("W15 offline, a list and its pin open read-only", async () => {
    h.listItems = [listItem({ id: "srv-1", text: "- [ ] milk", pinned: true })];
    await renderThenOffline(h, ["/capture"]);
    await userEvent.setup().click(await screen.findByTestId("note-card"));
    await screen.findByTestId("note-editor-readonly");
    expect(screen.getByTestId("note-frame")).toContainElement(screen.getByRole("switch", { name: "Use in chat" }));
    expect(screen.getByRole("button", { name: "Unpin" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Tick milk" })).toHaveAttribute("aria-disabled", "true");
  });

  it("a clean row left behind the server does not swallow a change back to its old value", async () => {
    seedNote({ pinned: false }); // unpinned on another device since this one pinned it
    const synced: NoteFields = { ...BASE, pinned: true };
    await putDeviceNote("edit-srv-1", OWNER, { pinned: true }, editId({ ...BASE }));
    const row = (await rowOf("edit-srv-1"))!;
    await set(`${CAPTURE_NOTES_PREFIX}meta:edit-srv-1`, { ...row, fields: synced, base: synced, acked_rev: row.rev });
    const user = userEvent.setup();
    await openEditor();
    await user.click(screen.getByRole("button", { name: "Pin" }));
    await waitFor(() => expect(h.server.notes.get("srv-1")!.pinned).toBe(true));
  });
});

describe("a photo or recording this device couldn't keep (LUM-1191)", () => {
  const ASK = "Leave without saving?";

  async function refused(path = "/capture/new") {
    stubObjectUrls();
    __setCaptureNotesFaultForTests((label) => {
      if (label === "add-attachment") throw new Error("quota");
    });
    const user = userEvent.setup();
    const view = renderCapture(h, [path]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await screen.findByTestId("note-memory-item");
    return { user, view };
  }
  const back = (user: ReturnType<typeof userEvent.setup>) => user.click(screen.getByRole("button", { name: "Back" }));

  it("Back asks; Stay keeps the editor and the item, Leave goes", async () => {
    const { user } = await refused();
    expect(hasMemoryOnly()).toBe(true);

    await back(user);
    expect(await screen.findByRole("alertdialog", { name: ASK })).toHaveTextContent("You can download it first.");
    await confirmWith(user, "Stay");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.getByTestId("note-memory-item")).toBeInTheDocument();
    expect(where()).not.toBe("/capture");

    await back(user);
    await confirmWith(user, "Leave");
    await waitFor(() => expect(where()).toBe("/capture"));
    await waitFor(() => expect(hasMemoryOnly()).toBe(false));
  });

  it("after Discard there is no question", async () => {
    const { user } = await refused();
    await user.click(within(screen.getByTestId("note-memory-item")).getByRole("button", { name: "Discard" }));
    expect(hasMemoryOnly()).toBe(false);

    await back(user);

    await waitFor(() => expect(where()).toBe("/capture"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("a recording stopped by Back that cannot be stored is asked about too", async () => {
    installMockMediaRecorder();
    __setCaptureNotesFaultForTests((label) => {
      if (label === "add-attachment") throw new Error("quota");
    });
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    await user.click(screen.getByRole("button", { name: "Voice" }));
    await screen.findByTestId("recording-status");

    await back(user);
    await confirmWith(user, "Keep");

    expect(await screen.findByRole("alertdialog", { name: ASK })).toBeInTheDocument();
    expect(where()).not.toBe("/capture");
  });

  it("Save as a new note asks too", async () => {
    seedNote();
    const { user } = await refused("/capture/srv-1");
    h.server.notes.delete("srv-1");
    await user.type(noteBody(), " more");
    await waitFor(() => expect(screen.getByTestId("note-status").textContent).toBe(GONE_COPY));

    await user.click(screen.getByRole("button", { name: "Save as a new note" }));
    await screen.findByRole("alertdialog", { name: ASK });
    await confirmWith(user, "Stay");

    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.getByTestId("note-memory-item")).toBeInTheDocument();
    expect(where()).toBe("/capture/srv-1");
  });

  /** A photo whose bytes the device is still reading; `fail` ends the read, so it is not stored. */
  function slowPhoto() {
    const photo = png();
    let fail: () => void = () => undefined;
    Object.defineProperty(photo, "arrayBuffer", {
      value: () => new Promise<ArrayBuffer>((_, reject) => (fail = () => reject(new Error("quota")))),
    });
    return { photo, fail: () => act(async () => fail()) };
  }
  const pause = () => act(() => new Promise<void>((r) => setTimeout(r, 100)));

  it("Back waits for a photo still being stored, and asks when it could not be", async () => {
    stubObjectUrls();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    const { photo, fail } = slowPhoto();
    await user.upload(screen.getByTestId("note-photos-input"), photo);

    await back(user);
    await back(user);
    await pause();
    expect(where()).not.toBe("/capture");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await fail();

    expect(await screen.findByRole("alertdialog", { name: ASK })).toBeInTheDocument();
    await confirmWith(user, "Leave");
    await waitFor(() => expect(where()).toBe("/capture"));
  });

  it("Save as a new note waits for a photo still being stored, too", async () => {
    stubObjectUrls();
    seedNote();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/srv-1"]);
    await signedIn();
    await screen.findByLabelText("Note");
    h.server.notes.delete("srv-1");
    await user.type(noteBody(), " more");
    await waitFor(() => expect(screen.getByTestId("note-status").textContent).toBe(GONE_COPY));
    const { photo, fail } = slowPhoto();
    await user.upload(screen.getByTestId("note-photos-input"), photo);

    await user.click(screen.getByRole("button", { name: "Save as a new note" }));
    await pause();
    expect(where()).toBe("/capture/srv-1");
    await fail();

    expect(await screen.findByRole("alertdialog", { name: ASK })).toBeInTheDocument();
    expect(where()).toBe("/capture/srv-1");
  });

  it("a second Back during that wait does not go back twice", async () => {
    stubObjectUrls();
    const user = userEvent.setup();
    renderCapture(h, ["/capture/device/earlier", "/capture", "/capture/new"]);
    await signedIn();
    await screen.findByLabelText("Note");
    const photo = png();
    let finish: () => void = () => undefined;
    Object.defineProperty(photo, "arrayBuffer", {
      value: () => new Promise<ArrayBuffer>((resolve) => (finish = () => resolve(new ArrayBuffer(3)))),
    });
    await user.upload(screen.getByTestId("note-photos-input"), photo);
    window.history.replaceState({ idx: 2 }, "");

    await back(user);
    await back(user);
    await act(async () => finish());
    await waitFor(() => expect(where()).not.toContain("/capture/new"));
    await act(() => new Promise<void>((r) => setTimeout(r, 1500)));

    expect(where()).toBe("/capture");
    window.history.replaceState(null, "");
  });
});
