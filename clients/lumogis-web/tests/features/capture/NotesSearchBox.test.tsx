// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The search box above the notes, through the page (LUM-977 step 3).

import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { __setNoteEngineOptionsForTests } from "../../../src/features/capture/noteEditorSupport";
import { putDeviceNote, type RowIdentity } from "../../../src/pwa/captureOutbox";
import {
  goTo,
  listItem,
  makeHarness,
  OWNER,
  renderCapture,
  renderThenOffline,
  resetCaptureTest,
  setNavigatorOnline,
  signedIn,
  where,
  type Harness,
} from "./harness";

let h: Harness;
beforeEach(async () => {
  await resetCaptureTest();
  h = makeHarness();
  h.listItems = [listItem({ id: "n1", title: "Oat milk" }), listItem({ id: "n2", title: "Bread" })];
});
afterEach(() => {
  __setNoteEngineOptionsForTests(undefined);
  vi.restoreAllMocks();
  setNavigatorOnline(true);
});

const newId = (): RowIdentity => ({ origin: "new", base: null, sessionId: "s" });
const box = (): HTMLElement => screen.getByRole("textbox", { name: "Search your notes" });
const names = (): string[] => screen.queryAllByTestId("note-card").map((c) => c.getAttribute("aria-label") ?? "");
const searches = (): string[] =>
  h.listCalls.map((c) => new URLSearchParams(c).get("q")).filter((q): q is string => q !== null);

describe("search above the notes", () => {
  it("W22 one character asks nothing; two or more ask once after the typing stops, and the URL follows", async () => {
    const user = userEvent.setup();
    renderCapture(h);
    await signedIn();
    await screen.findAllByTestId("note-card");
    await user.type(box(), "m");
    await new Promise((r) => setTimeout(r, 400));
    expect(searches()).toEqual([]);
    expect(where()).toBe("/capture");

    await user.type(box(), "ilk");
    await waitFor(() => expect(where()).toBe("/capture?q=milk"));
    await waitFor(() => expect(searches()).toEqual(["milk"]));

    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(box()).toHaveValue("");
    await waitFor(() => expect(where()).toBe("/capture"));
  });

  it("opening /capture?q= fills the box and searches", async () => {
    renderCapture(h, ["/capture?q=milk"]);
    await signedIn();
    expect(box()).toHaveValue("milk");
    await waitFor(() => expect(searches()).toEqual(["milk"]));
  });

  it("shows this device's matching notes first and says when nothing matches", async () => {
    await putDeviceNote("dev1", OWNER, { text: "milk on the device" }, newId());
    await putDeviceNote("dev2", OWNER, { text: "something else" }, newId());
    h.listItems = [];
    const user = userEvent.setup();
    renderCapture(h, ["/capture?q=milk"]);
    await signedIn();
    await waitFor(() => expect(names()).toEqual(["milk on the device, not synced"]));
    await user.clear(box());
    await user.type(box(), "quokka");
    expect((await screen.findByTestId("notes-no-match")).textContent).toContain("quokka");
  });

  it("W24 offline it searches the notes on this device only, and says so", async () => {
    await putDeviceNote("dev1", OWNER, { text: "milk on the device" }, newId());
    await putDeviceNote("dev2", OWNER, { text: "bread on the device" }, newId());
    const user = userEvent.setup();
    await renderThenOffline(h, ["/capture"]);
    await user.type(box(), "milk");
    expect(await screen.findByTestId("notes-search-offline")).toHaveTextContent("Searching notes on this device only.");
    await waitFor(() => expect(names()).toEqual(["milk on the device, not synced"]));
    expect(searches()).toEqual([]);
  });

  it("W25 a failed search says so, offers Try again and keeps this device's matches", async () => {
    await putDeviceNote("dev1", OWNER, { text: "milk on the device" }, newId());
    h.searchFails = true;
    const user = userEvent.setup();
    renderCapture(h, ["/capture?q=milk"]);
    await signedIn();
    const error = await screen.findByTestId("notes-search-error", {}, { timeout: 5000 });
    expect(error).toHaveTextContent("Search isn't available right now.");
    await waitFor(() => expect(names()).toEqual(["milk on the device, not synced"]));
    expect(screen.queryByTestId("notes-no-match")).toBeNull();

    h.searchFails = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByTestId("notes-search-error")).toBeNull());
  });

  it("words typed just before the URL is cleared do not come back", async () => {
    const user = userEvent.setup();
    renderCapture(h, ["/capture?q=bread"]);
    await signedIn();
    await user.type(box(), "s");
    await goTo("/capture");
    await new Promise((r) => setTimeout(r, 400));
    expect(where()).toBe("/capture");
    expect(box()).toHaveValue("");
  });
});
