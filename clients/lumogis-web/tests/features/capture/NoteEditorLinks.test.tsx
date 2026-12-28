// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the editor follows the pages read from a note's links (LUM-1102): it polls while the
// server says a read is pending, stops when it is done, refetches only when the link set changed,
// and a new note's first save starts the follow once its id is known.

import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { makeHarness, renderCapture, resetCaptureTest, setNavigatorOnline, signedIn, type Harness } from "./harness";

let h: Harness;

beforeEach(async () => {
  await resetCaptureTest();
  h = makeHarness();
});

afterEach(() => {
  vi.unstubAllGlobals();
  setNavigatorOnline(true);
});

const waiting = { id: "l1", url: "https://example.org/a", state: "waiting", can_retry: false };
const read = {
  id: "l1",
  url: "https://example.org/a",
  state: "read",
  page_title: "Heat pumps explained",
  page_site: "Home Energy Journal",
  can_retry: false,
};

async function open(text: string, detail: Record<string, unknown>): Promise<void> {
  h.server.seed({ id: "srv-1", title: "T", text } as Parameters<Harness["server"]["seed"]>[0]);
  h.detailPatch["srv-1"] = detail;
  renderCapture(h, ["/capture/srv-1"]);
  await signedIn();
  await screen.findByTestId("note-editor");
}

describe("the editor and link pages", () => {
  it("L1 shows 'Reading the page…', polls while links_pending, then shows the title without a reopen", async () => {
    await open("see https://example.org/a", { links: [waiting], links_pending: true });
    expect(await screen.findByText("Reading the page…")).toBeTruthy();
    const reads = h.detailCalls.length;

    h.detailPatch["srv-1"] = { links: [read], links_pending: false };
    await waitFor(() => expect(screen.getByText("Heat pumps explained")).toBeTruthy(), { timeout: 8000 });
    expect(h.detailCalls.length).toBeGreaterThan(reads);

    // done: the poll stops
    const after = h.detailCalls.length;
    await new Promise((r) => setTimeout(r, 5600));
    expect(h.detailCalls.length).toBe(after);
  }, 20_000);

  it("L2 a note that shows a link shows its pages when opened", async () => {
    await open("see https://example.org/a", { links: [read], links_pending: false });
    expect(await screen.findByText("Heat pumps explained")).toBeTruthy();
  });

  it("L3 a note without a link shows no link pages", async () => {
    await open("no links here", {});
    expect(screen.queryByTestId("note-link-pages")).toBeNull();
  });

  it("L4 an autosave that changes only words does not refetch the detail; one that adds a link does", async () => {
    await open("see https://example.org/a", { links: [read], links_pending: false });
    await screen.findByText("Heat pumps explained");
    const textbox = screen.getByLabelText("Note");
    fireEvent.change(textbox, { target: { value: "see https://example.org/a today" } });
    await waitFor(() => expect(screen.getByText("Saved")).toBeTruthy());
    const afterWords = h.detailCalls.length;
    await new Promise((r) => setTimeout(r, 400));
    expect(h.detailCalls.length).toBe(afterWords);

    h.detailPatch["srv-1"] = { links: [read, { ...waiting, id: "l2", url: "https://example.org/b" }], links_pending: true };
    fireEvent.change(textbox, { target: { value: "see https://example.org/a and https://example.org/b" } });
    await waitFor(() => expect(h.detailCalls.length).toBeGreaterThan(afterWords), { timeout: 4000 });
    expect(await screen.findByText("Reading the page…")).toBeTruthy();
  }, 15_000);
});
