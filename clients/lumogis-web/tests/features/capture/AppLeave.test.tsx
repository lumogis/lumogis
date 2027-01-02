// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the shell's navigation leaves a note only after asking, when a photo or recording
// exists only on the page (LUM-1191). The real shell routes and note editor.

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ShellRoutes } from "../../../src/App";
import { AuthProvider, useAuth } from "../../../src/auth/AuthProvider";
import { __setCaptureNotesFaultForTests } from "../../../src/pwa/captureOutbox";
import {
  LocationProbe,
  makeHarness,
  png,
  resetCaptureTest,
  stubObjectUrls,
  where,
  type Harness,
} from "./harness";

let h: Harness;
beforeEach(async () => {
  await resetCaptureTest();
  h = makeHarness();
  stubObjectUrls();
});
afterEach(() => {
  __setCaptureNotesFaultForTests(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ASK = "Leave without saving?";

function Ready(): JSX.Element | null {
  return useAuth().status === "authenticated" ? <span data-testid="reconciled" /> : null;
}

async function openNewNote() {
  render(
    <MemoryRouter initialEntries={["/capture/new"]}>
      <AuthProvider client={h.client} skipRefreshOnMount>
        <Ready />
        <LocationProbe />
        <ShellRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
  await screen.findByTestId("reconciled");
  await screen.findByLabelText("Note");
  return userEvent.setup();
}

/** The sidebar's link. On the editor's routes the phone's tab bar is not shown. */
const search = () => screen.getAllByRole("link", { name: "Search" })[0]!;
const answer = async (user: ReturnType<typeof userEvent.setup>, label: string) =>
  user.click(within(await screen.findByRole("alertdialog", { name: ASK })).getByRole("button", { name: label }));

describe("leaving a note by the shell's navigation", () => {
  it("the sidebar asks; Stay keeps the note, Leave goes", async () => {
    __setCaptureNotesFaultForTests((label) => {
      if (label === "add-attachment") throw new Error("quota");
    });
    const user = await openNewNote();
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await screen.findByTestId("note-memory-item");

    await user.click(search());
    await answer(user, "Stay");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.getByTestId("note-memory-item")).toBeInTheDocument();
    expect(where()).not.toBe("/search");

    await user.click(search());
    await answer(user, "Leave");
    await waitFor(() => expect(where()).toBe("/search"));
  });

  it("waits for a photo still being stored, and asks when it could not be", async () => {
    const user = await openNewNote();
    const photo = png();
    let fail: () => void = () => undefined;
    Object.defineProperty(photo, "arrayBuffer", {
      value: () => new Promise<ArrayBuffer>((_, reject) => (fail = () => reject(new Error("quota")))),
    });
    await user.upload(screen.getByTestId("note-photos-input"), photo);

    await user.click(search());
    await user.click(search());
    await act(() => new Promise<void>((r) => setTimeout(r, 100)));
    expect(where()).not.toBe("/search");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await act(async () => fail());

    await answer(user, "Leave");
    await waitFor(() => expect(where()).toBe("/search"));
  });

  it.each([
    ["the speaker request line", "speaker-request-line", "/speaker/r1"],
    ["the AI model notice", "lumogis-model-notice", "/settings/models"],
  ])("the link in %s asks too", async (_, notice, to) => {
    const real = h.client.getJson.bind(h.client);
    vi.spyOn(h.client, "getJson").mockImplementation(<T,>(path: string, init?: RequestInit): Promise<T> => {
      if (path.endsWith("/auth/me"))
        return Promise.resolve({ id: "u1", email: "alice@home.lan", role: "admin" } as T);
      if (path === "/api/v1/speaker-requests") return Promise.resolve({ requests: [{ id: "r1" }] } as T);
      if (path === "/api/v1/models") return Promise.resolve({ models: [], model_notice: "none" } as T);
      return real<T>(path, init);
    });
    __setCaptureNotesFaultForTests((label) => {
      if (label === "add-attachment") throw new Error("quota");
    });
    const user = await openNewNote();
    await user.upload(screen.getByTestId("note-photos-input"), png());
    await screen.findByTestId("note-memory-item");
    // The model notice also has the card guide, which opens in a new tab.
    const link = () => within(screen.getByTestId(notice)).getAllByRole("link")[0]!;
    await screen.findByTestId(notice);
    expect(link()).toHaveAttribute("href", to);
    const before = where();

    await user.click(link());
    await answer(user, "Stay");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(where()).toBe(before);

    await user.click(link());
    await answer(user, "Leave");
    await waitFor(() => expect(where()).toBe(to));
  });

  it("goes at once when nothing is at risk", async () => {
    const user = await openNewNote();
    await user.click(search());
    expect(where()).toBe("/search");
  });
});
