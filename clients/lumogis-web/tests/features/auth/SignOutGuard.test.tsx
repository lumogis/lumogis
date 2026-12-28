// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — signing out with notes that are only on this device (LUM-933). Real device-note store
// (fake-indexeddb); only the session and the upload are stubbed.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { clear as clearIdb } from "idb-keyval";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SignOutGuard } from "../../../src/features/auth/SignOutGuard";
import { useRequestSignOut } from "../../../src/features/auth/signOutRequest";
import * as outbox from "../../../src/pwa/captureOutbox";
import { randomUuid } from "../../../src/util/uuid";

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
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

beforeEach(async () => {
  vi.restoreAllMocks();
  logout.mockReset();
  logout.mockImplementation(async () => {});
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
});
