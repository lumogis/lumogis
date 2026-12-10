// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the notes grid's first paint (LUM-1076). The grid draws no note card until this
// device's notes have been read, so a note with an unsent edit never shows the server's words
// first (ADR 326). The read is held open here to prove it; a separate file keeps the
// `listDeviceNotes` mock out of CapturePage.test.tsx.
//
// No Playwright spec: the window is a few milliseconds of IndexedDB timing that a browser test
// cannot hold open without faking IndexedDB, and it would assert the same logic these cases
// prove deterministically.

import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { __setNoteEngineOptionsForTests } from "../../../src/features/capture/noteEditorSupport";
import {
  listDeviceNotes,
  putDeviceNote,
  type NoteFields,
  type RowIdentity,
} from "../../../src/pwa/captureOutbox";
import { listItem, makeHarness, OWNER, renderCapture, resetCaptureTest, setNavigatorOnline, signedIn, type Harness } from "./harness";

vi.mock("../../../src/pwa/captureOutbox", async (importOriginal) => {
  const m = await importOriginal<typeof import("../../../src/pwa/captureOutbox")>();
  return { ...m, listDeviceNotes: vi.fn(m.listDeviceNotes) };
});

type Outbox = typeof import("../../../src/pwa/captureOutbox");

let h: Harness;
let actual: Outbox;

beforeEach(async () => {
  actual = await vi.importActual<Outbox>("../../../src/pwa/captureOutbox");
  // Vitest 4's restoreAllMocks restores spies only; a held or rejecting listing would leak into
  // the next test without this reset.
  vi.mocked(listDeviceNotes).mockImplementation(actual.listDeviceNotes);
  await resetCaptureTest();
  h = makeHarness();
});
afterEach(() => {
  __setNoteEngineOptionsForTests(undefined);
  vi.restoreAllMocks();
  vi.mocked(listDeviceNotes).mockImplementation(actual.listDeviceNotes);
  setNavigatorOnline(true);
});

const newId = (): RowIdentity => ({ origin: "new", base: null, sessionId: "s" });
const BASE: NoteFields = { title: "Server title", text: "server text", url: null, in_chat: true, pinned: false };
const editId = (id: string): RowIdentity => ({ origin: "edit", serverCaptureId: id, base: BASE, sessionId: "s" });
const cards = (): HTMLElement[] => screen.queryAllByTestId("note-card");

/** Holds every device listing until `release()`, so a refresh cannot slip past. */
function holdDeviceListing(): () => void {
  let release!: () => void;
  const gate = new Promise<void>((r) => {
    release = r;
  });
  vi.mocked(listDeviceNotes).mockImplementation(async (o) => {
    await gate;
    return actual.listDeviceNotes(o);
  });
  return release;
}

/** The server's answer has been requested; give it time to land while the device read is held. */
async function afterServerPage(): Promise<void> {
  await waitFor(() => expect(h.listCalls.length).toBeGreaterThan(0));
  await act(() => new Promise<void>((r) => setTimeout(r, 50)));
}

function seedServerNoteWithUnsentEdit(): void {
  h.listItems = [listItem({ id: "n1", title: "Renamed on another device", text: "server text" })];
}

describe("the notes grid first paint", () => {
  it("P1 a note with an unsent edit never shows the server's words first", async () => {
    seedServerNoteWithUnsentEdit();
    await putDeviceNote("edit-n1", OWNER, { text: "my edit" }, editId("n1"));
    const release = holdDeviceListing();
    renderCapture(h);
    await signedIn();
    await afterServerPage();

    expect(cards()).toHaveLength(0);
    expect(screen.queryByText(/server text/)).toBeNull();
    expect(screen.queryByText("No notes yet")).toBeNull();

    release();
    const card = await screen.findByRole("button", { name: /not synced/ });
    expect(card.textContent).toContain("my edit");
    expect(card.textContent).toContain("Renamed on another device");
    expect(card.textContent).not.toContain("server text");
    expect(cards()).toHaveLength(1);
  });

  it("P2 a failed device listing never holds the grid back", async () => {
    h.listItems = [listItem({ id: "n1", title: "Shopping" })];
    vi.mocked(listDeviceNotes).mockImplementation(async () => {
      throw new Error("indexeddb unavailable");
    });
    renderCapture(h);
    await signedIn();
    expect(await screen.findByRole("button", { name: "Shopping" })).toBeInTheDocument();
    expect(screen.queryByText("No notes yet")).toBeNull();
  });

  it("P3 a failed list shows no error page before the device's notes are read", async () => {
    h.listFails = true;
    await putDeviceNote("new-1", OWNER, { text: "offline words" }, newId());
    const release = holdDeviceListing();
    renderCapture(h);
    await signedIn();
    await afterServerPage();

    expect(screen.queryByRole("alert")).toBeNull();
    expect(cards()).toHaveLength(0);

    release();
    expect(await screen.findByRole("button", { name: /offline words, not synced/ })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("P3b with nothing unsent on the device, the error page still shows once the read lands", async () => {
    h.listFails = true;
    const release = holdDeviceListing();
    renderCapture(h);
    await signedIn();
    await afterServerPage();
    expect(screen.queryByRole("alert")).toBeNull();

    release();
    // The gate delays the error page, it does not hide it. Role, not copy: a 500 gets generic text.
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("P4 search results wait for the device read too", async () => {
    seedServerNoteWithUnsentEdit();
    await putDeviceNote("edit-n1", OWNER, { text: "my edit" }, editId("n1"));
    const release = holdDeviceListing();
    renderCapture(h, ["/capture?q=server"]);
    await signedIn();
    await afterServerPage();

    expect(cards()).toHaveLength(0);
    expect(screen.queryByText(/server text/)).toBeNull();

    release();
    const card = await screen.findByRole("button", { name: /not synced/ });
    expect(card.textContent).toContain("my edit");
    expect(card.textContent).not.toContain("server text");
    expect(cards()).toHaveLength(1);
  });
});
