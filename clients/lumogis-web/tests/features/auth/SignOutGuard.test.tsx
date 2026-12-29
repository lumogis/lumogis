// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — signing out with notes that are only on this device (LUM-933). Real device-note store
// (fake-indexeddb); only the session and the upload are stubbed.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear as clearIdb } from "idb-keyval";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { SignOutGuard } from "../../../src/features/auth/SignOutGuard";
import { useRequestSignOut } from "../../../src/features/auth/signOutRequest";
import { setMemoryOnly, trackStoring } from "../../../src/features/capture/memoryOnlyNotes";
import { useNoteAutosave, type EngineDeps, type NoteEngine } from "../../../src/features/capture/noteAutosave";
import { buildEngineDeps } from "../../../src/features/capture/noteEditorSupport";
import * as outbox from "../../../src/pwa/captureOutbox";
import { randomUuid } from "../../../src/util/uuid";
import { createFakeCaptureServer, type FakeCaptureServer } from "../../pwa/fakeCaptureServer";

const logout = vi.fn(async () => {});
const auth = { client: {}, user: { id: "u-a", email: "a@home.lan", role: "user" }, logout };
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => auth }));

function SignOutButton(): JSX.Element {
  const signOut = useRequestSignOut();
  return (
    <button type="button" onClick={signOut}>
      Sign out
    </button>
  );
}

function renderGuard(): void {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignOutGuard>
        <SignOutButton />
      </SignOutGuard>
    </QueryClientProvider>,
  );
}

async function addNote(owner = "u-a"): Promise<string> {
  const id = randomUuid();
  await outbox.putDeviceNote(id, owner, { text: "only here" }, { origin: "new", base: null, sessionId: "s" });
  return id;
}

const waiting = async (owner = "u-a"): Promise<number> => (await outbox.listDeviceNotes(owner)).length;
const pause = (ms: number) => act(() => new Promise<void>((r) => setTimeout(r, ms)));
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

beforeEach(async () => {
  vi.restoreAllMocks();
  logout.mockReset();
  logout.mockImplementation(async () => {});
  setMemoryOnly("open-note", false);
  await clearIdb();
  outbox.__resetCaptureNotesForTests();
});

describe("SignOutGuard", () => {
  it("signs out at once when nothing of this member's is waiting", async () => {
    await addNote("u-b");
    renderGuard();
    await press("Sign out");
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("shows the count; Cancel stays signed in", async () => {
    await addNote();
    await addNote();
    renderGuard();
    await press("Sign out");
    expect(await screen.findByRole("alertdialog", { name: "2 notes aren't synced yet" })).toBeInTheDocument();
    await press("Cancel");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(logout).not.toHaveBeenCalled();
  });

  it("Keep signs out and leaves the note on the device", async () => {
    await addNote();
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog", { name: "1 note isn't synced yet" });
    await press("Keep and sign out");
    expect(logout).toHaveBeenCalledTimes(1);
    expect(await waiting()).toBe(1);
  });

  it("Discard removes only this member's notes, also one an open editor writes back while signing out", async () => {
    const id = await addNote();
    await addNote("u-b");
    logout.mockImplementation(async () => {
      await outbox.putDeviceNote(id, "u-a", { text: "last words" }, { origin: "new", base: null, sessionId: "s" });
    });
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog");
    await press("Discard and sign out");
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    await waitFor(async () => expect(await waiting()).toBe(0));
    expect(await waiting("u-b")).toBe(1);
  });

  it("Sync uploads the listed notes, then signs out", async () => {
    const id = await addNote();
    const sync = vi.spyOn(outbox, "syncDeviceNotes").mockImplementation(async () => {
      await outbox.discardOutboxItem(id, "u-a"); // stands in for a finished upload
      return {} as outbox.SyncDeviceNotesResult;
    });
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog");
    await press("Sync and sign out");
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(sync).toHaveBeenCalledWith(auth.client, "u-a", { onlyIds: [id] });
  });

  it("a sync that leaves notes behind says so and does not sign out", async () => {
    await addNote();
    vi.spyOn(outbox, "syncDeviceNotes").mockRejectedValue(new TypeError("offline"));
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog");
    await press("Sync and sign out");
    expect(await screen.findByRole("alert")).toHaveTextContent("One note couldn't be synced.");
    expect(logout).not.toHaveBeenCalled();
    expect(await waiting()).toBe(1);
  });

  it("Cancel during a sync stays signed in when the sync finishes", async () => {
    const id = await addNote();
    let finish: () => void = () => undefined;
    vi.spyOn(outbox, "syncDeviceNotes").mockImplementation(async () => {
      await new Promise<void>((resolve) => (finish = resolve));
      await outbox.discardOutboxItem(id, "u-a");
      return {} as outbox.SyncDeviceNotesResult;
    });
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog");
    await press("Sync and sign out");
    await press("Cancel");
    finish();
    await waitFor(async () => expect(await waiting()).toBe(0));
    expect(logout).not.toHaveBeenCalled();
  });

  it("a device store that cannot be read does not block signing out", async () => {
    vi.spyOn(outbox, "listDeviceNotes").mockRejectedValue(new Error("blocked"));
    renderGuard();
    await press("Sign out");
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it("asks first while a note holds a photo or recording only on the page (LUM-1191)", async () => {
    setMemoryOnly("open-note", true);
    renderGuard();
    await press("Sign out");
    expect(await screen.findByRole("alertdialog", { name: "Sign out without saving?" })).toBeInTheDocument();
    await press("Cancel");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(logout).not.toHaveBeenCalled();

    await press("Sign out");
    await screen.findByRole("alertdialog", { name: "Sign out without saving?" });
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it("goes on to the question about unsent notes, and asks nothing once the editor closed (LUM-1191)", async () => {
    await addNote();
    setMemoryOnly("open-note", true);
    renderGuard();
    await press("Sign out");
    await screen.findByRole("alertdialog", { name: "Sign out without saving?" });
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out" }));
    await screen.findByRole("alertdialog", { name: "1 note isn't synced yet" });
    expect(logout).not.toHaveBeenCalled();
    await press("Cancel");

    setMemoryOnly("open-note", false);
    await press("Sign out");
    await screen.findByRole("alertdialog", { name: "1 note isn't synced yet" });
  });

  describe("with a note open in this tab", () => {
    const E = { title: "", text: "", url: null, in_chat: true, pinned: false };
    let server: FakeCaptureServer;
    let engine: NoteEngine;
    let noteId: string;

    /** The editor's engine as the page makes it, over the real device store and a fake server. */
    function OpenNote({ over }: { over: Partial<EngineDeps> }): null {
      const made = useNoteAutosave(() => {
        const tokens = new AccessTokenStore();
        tokens.set("tok");
        const client = new ApiClient({ tokens, fetchImpl: server.fetch });
        client.setSessionUserId("u-a");
        const none = () => undefined;
        return {
          init: { localId: noteId, identity: { origin: "new", base: null, sessionId: "s" }, fields: E, isNew: true },
          deps: { ...buildEngineDeps(client, "u-a", { onAcked: none, onServerId: none, onDeleted: none }), ...over },
          opts: { localDebounceMs: 10, syncDebounceMs: 600 },
        };
      }, noteId);
      if (made.engine) engine = made.engine;
      return null;
    }

    async function openWithUnsentWords(over: Partial<EngineDeps> = {}): Promise<void> {
      server = createFakeCaptureServer();
      noteId = randomUuid();
      render(
        <QueryClientProvider client={new QueryClient()}>
          <SignOutGuard>
            <SignOutButton />
            <OpenNote over={over} />
          </SignOutGuard>
        </QueryClientProvider>,
      );
      act(() => engine.change({ ...E, text: "not sent yet" }));
      await waitFor(async () => expect(await outbox.getDeviceNote(noteId, "u-a")).not.toBeNull());
      await press("Sign out");
      await screen.findByRole("alertdialog");
    }

    it("discarded words are neither written back nor uploaded while signing out", async () => {
      let done: () => void = () => undefined;
      logout.mockImplementation(() => new Promise<void>((r) => (done = r)));
      await openWithUnsentWords();
      await press("Discard and sign out");
      await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
      await pause(1200); // past every timer of the engine
      expect(await waiting()).toBe(0);
      expect(server.requests).toEqual([]);
      await act(async () => done());
    });

    it("a discard that fails leaves the note as it was: it goes on saving", async () => {
      await openWithUnsentWords();
      vi.spyOn(outbox, "discardOutboxItem").mockRejectedValueOnce(new Error("blocked"));
      await press("Discard and sign out");
      expect(await screen.findByRole("alert")).toHaveTextContent("couldn't discard everything");
      act(() => engine.change({ ...E, text: "not sent yet, and more" }));
      await waitFor(() => expect(server.noteByClientId(noteId)?.text).toBe("not sent yet, and more"), { timeout: 3000 });
      expect(logout).not.toHaveBeenCalled();
    });

    /** The engine's writes to the device, held until `rest` once `held` is set. */
    function slowDevice() {
      let go: () => void = () => undefined;
      const gate = new Promise<void>((r) => (go = r));
      const device = { held: false, rest: () => go() };
      const over: Partial<EngineDeps> = {
        store: {
          ...buildEngineDeps(new ApiClient({ tokens: new AccessTokenStore() }), "u-a", {
            onAcked: () => undefined,
            onServerId: () => undefined,
            onDeleted: () => undefined,
          }).store,
          put: async (id, patch, create) => {
            if (device.held) await gate;
            return outbox.putDeviceNote(id, "u-a", patch, create);
          },
        },
      };
      return { device, over };
    }

    /** Words whose write to the device is still on its way when Discard is pressed. */
    async function typeSlowly(device: { held: boolean }): Promise<void> {
      device.held = true;
      act(() => engine.change({ ...E, text: "not sent yet, more" }));
      await pause(50); // past the local debounce
    }

    it("Cancel while the note comes to rest discards nothing", async () => {
      const { device, over } = slowDevice();
      await openWithUnsentWords(over);
      await typeSlowly(device);
      const discard = vi.spyOn(outbox, "discardOutboxItem");
      await press("Discard and sign out");
      await press("Cancel");
      await act(async () => device.rest());
      await waitFor(() => expect(server.noteByClientId(noteId)?.text).toBe("not sent yet, more"), { timeout: 3000 });
      expect(discard).not.toHaveBeenCalled();
      expect(logout).not.toHaveBeenCalled();
    });

    it("a note that never comes to rest does not block the discard for long", async () => {
      const { device, over } = slowDevice();
      await openWithUnsentWords(over);
      await typeSlowly(device);
      await press("Discard and sign out");
      await pause(1000);
      expect(logout).not.toHaveBeenCalled();
      await waitFor(() => expect(logout).toHaveBeenCalledTimes(1), { timeout: 3000 });
      expect(await waiting()).toBe(0);
    }, 10_000);

    it("Discard does not wait for a running upload: the words typed after it began are never sent", async () => {
      await openWithUnsentWords();
      const upload = server.hold((q) => q.method === "PATCH");
      await upload.reached;
      act(() => engine.change({ ...E, text: "not sent yet, more" }));
      await waitFor(async () => expect((await outbox.getDeviceNote(noteId, "u-a"))?.fields.text).toBe("not sent yet, more"));
      await press("Discard and sign out");
      await pause(200);
      expect(logout).toHaveBeenCalledTimes(1); // while the upload is still held
      await act(async () => upload.release());
      await pause(300);
      expect(server.noteByClientId(noteId)?.text).toBe("not sent yet");
      expect(server.requests.filter((q) => q.method === "PATCH")).toHaveLength(1);
      expect(await outbox.getDeviceNote(noteId, "u-a")).toBeNull();
    });

    it("a discard that fails for another row while the upload runs still sends the words typed since it began", async () => {
      const other = await addNote();
      await openWithUnsentWords();
      const real = outbox.discardOutboxItem;
      vi.spyOn(outbox, "discardOutboxItem").mockImplementation(async (id, owner) => {
        if (id === other) throw new Error("blocked");
        return real(id, owner);
      });
      const upload = server.hold((q) => q.method === "PATCH");
      await upload.reached;
      act(() => engine.change({ ...E, text: "not sent yet, more" }));
      await waitFor(async () => expect((await outbox.getDeviceNote(noteId, "u-a"))?.fields.text).toBe("not sent yet, more"));
      await press("Discard and sign out");
      expect(await screen.findByRole("alert")).toHaveTextContent("couldn't discard everything");
      await pause(100);
      await act(async () => upload.release());
      await waitFor(() => expect(server.noteByClientId(noteId)?.text).toBe("not sent yet, more"), { timeout: 3000 });
      expect(logout).not.toHaveBeenCalled();
    });

    it.each(["fails", "is cancelled"])("a discard that %s after it began deleting keeps the open note's words on the device", async (how) => {
      await openWithUnsentWords({ isOnline: () => false });
      const real = outbox.discardOutboxItem;
      let finish: () => void = () => undefined;
      const slow = new Promise<void>((r) => (finish = r));
      vi.spyOn(outbox, "discardOutboxItem").mockImplementationOnce(async (id, owner) => {
        await real(id, owner);
        if (how === "fails") throw new Error("blocked");
        await slow;
      });
      await press("Discard and sign out");
      if (how === "is cancelled") {
        await waitFor(async () => expect(await outbox.getDeviceNote(noteId, "u-a")).toBeNull());
        await press("Cancel");
        await act(async () => finish());
      }
      await waitFor(async () => expect((await outbox.getDeviceNote(noteId, "u-a"))?.fields.text).toBe("not sent yet"));
      expect(logout).not.toHaveBeenCalled();
    });
  });

  /** A photo on its way into storage; `fail` leaves it only on the page. */
  function storing() {
    let done: () => void = () => undefined;
    const work = new Promise<void>((resolve) => (done = resolve));
    trackStoring(work);
    return {
      stored: async () => act(async () => done()),
      fail: async () =>
        act(async () => {
          setMemoryOnly("open-note", true);
          done();
        }),
    };
  }
  it("waits for a photo still being stored, and asks when it could not be", async () => {
    const photo = storing();
    renderGuard();
    await press("Sign out");
    await press("Sign out"); // a second press while waiting does nothing
    await pause(100);
    expect(logout).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).toBeNull();

    await photo.fail();
    await screen.findByRole("alertdialog", { name: "Sign out without saving?" });
    await press("Cancel");
    await pause(100);
    expect(logout).not.toHaveBeenCalled();
  });

  it("signs out once the photo is stored", async () => {
    const photo = storing();
    renderGuard();
    await press("Sign out");
    await photo.stored();
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("asks when a photo is still being stored after five seconds", async () => {
    const photo = storing();
    renderGuard();
    await press("Sign out");
    await pause(5200);
    expect(await screen.findByRole("alertdialog", { name: "Sign out without saving?" })).toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
    await photo.stored();
  }, 10_000);
});
