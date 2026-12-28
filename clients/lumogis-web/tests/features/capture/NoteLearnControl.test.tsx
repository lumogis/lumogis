// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — "Learn from this note" (LUM-977 step 4), through the real editor: the in-memory
// capture server holds the note, and the harness patches the server-computed `learn_status`
// into its detail.

import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  makeHarness,
  renderCapture,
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
});

afterEach(() => {
  vi.unstubAllGlobals();
  setNavigatorOnline(true);
});

async function open(over: Record<string, unknown> = {}, detail: Record<string, unknown> = {}): Promise<void> {
  h.server.seed({ id: "srv-1", title: "T", text: "Met Ada", ...over } as Parameters<Harness["server"]["seed"]>[0]);
  h.detailPatch["srv-1"] = detail;
  renderCapture(h, ["/capture/srv-1"]);
  await signedIn();
  await screen.findByTestId("note-editor");
}

const learnPosts = (): number => h.log.filter((l) => l === "POST /api/v1/captures/srv-1/learn").length;
const control = (): HTMLElement | null => screen.queryByTestId("note-learn");
/** The button starts disabled until the editor's engine is ready, so wait for that too. */
async function readyButton(name: string): Promise<HTMLElement> {
  await waitFor(() => expect(screen.getByRole("button", { name })).toBeEnabled());
  return screen.getByRole("button", { name });
}
const words = (): string => screen.getByTestId("note-learn-text").textContent ?? "";

describe("the Learn control", () => {
  it.each([
    ["never", "Learn from this note", "Adds the people, organisations, projects and ideas in this note to What Lumogis knows."],
    ["changed", "Learn again", "Changed since Lumogis learned from it"],
    ["failed", "Try again", "Lumogis couldn't learn from this note."],
  ])("%s offers %s", async (status, button, text) => {
    await open({}, { learn_status: status });
    await readyButton(button);
    expect(words()).toBe(text);
  });

  it("learning shows a disabled button", async () => {
    await open({}, { learn_status: "learning" });
    expect(await screen.findByRole("button", { name: "Learning…" })).toBeDisabled();
  });

  it("learned shows no button", async () => {
    await open({}, { learn_status: "learned" });
    await waitFor(() => expect(words()).toBe("Lumogis learned from this note."));
    expect(control()).toHaveTextContent("Learned");
    expect(control()!.querySelector("button")).toBeNull();
  });

  it("asks once, shows Learning…, then follows the note until it is Learned", async () => {
    await open({}, { learn_status: "never" });
    const reads = h.detailCalls.length;
    const button = await readyButton("Learn from this note");
    h.detailPatch["srv-1"] = { learn_status: "learning" };
    fireEvent.click(button);
    expect(await screen.findByRole("button", { name: "Learning…" })).toBeDisabled();
    expect(learnPosts()).toBe(1);
    expect(h.detailCalls.length).toBeGreaterThan(reads); // the detail was read again

    h.detailPatch["srv-1"] = { learn_status: "learned", learned_at: "2026-12-09T10:00:00Z" };
    // No click and no reload: the editor polls every 3 s while a Learn runs.
    await waitFor(() => expect(words()).toBe("Lumogis learned from this note."), { timeout: 6000 });
  }, 10_000);

  it.each([
    ["unavailable", "Learn isn't available: no AI model on this Lumogis is allowed to read notes."],
    ["empty", "Add some words first."],
  ])("an %s answer is said under the control and the button stays", async (answer, text) => {
    await open({}, { learn_status: "never" });
    h.learnStatus = answer;
    fireEvent.click(await readyButton("Learn from this note"));
    expect(await screen.findByTestId("note-learn-answer")).toHaveTextContent(text);
    expect(screen.getByRole("button", { name: "Learn from this note" })).toBeEnabled();
  });

  it("is disabled while the screen is ahead of the server", async () => {
    await open({}, { learn_status: "never" });
    await readyButton("Learn from this note");
    fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Met Ada and Grace" } });
    expect(screen.getByRole("button", { name: "Learn from this note" })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole("button", { name: "Learn from this note" })).toBeEnabled());
  });

  it("is disabled offline", async () => {
    await open({}, { learn_status: "never" });
    await readyButton("Learn from this note");
    setNavigatorOnline(false);
    await waitFor(() => expect(screen.getByRole("button", { name: "Learn from this note" })).toBeDisabled());
  });

  it("reads a learned note again after an edit, so the server can say Changed", async () => {
    await open({}, { learn_status: "learned" });
    await waitFor(() => expect(words()).toBe("Lumogis learned from this note."));
    h.detailPatch["srv-1"] = { learn_status: "changed" };
    fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Met Grace" } });
    expect(await screen.findByRole("button", { name: "Learn again" })).toBeInTheDocument();
  });

  it("reads it again after a tick too: a tick changes the words Learn reads", async () => {
    await open({ text: "Shopping\n- [ ] milk" }, { learn_status: "learned" });
    await waitFor(() => expect(words()).toBe("Lumogis learned from this note."));
    h.detailPatch["srv-1"] = { learn_status: "changed" };
    fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Shopping\n- [x] milk" } });
    expect(await screen.findByRole("button", { name: "Learn again" })).toBeInTheDocument();
  });

  it("is not offered on a checklist", async () => {
    await open({ text: "- [ ] milk" }, { learn_status: "never" });
    expect(control()).toBeNull();
  });

  it("is not offered on a note without words", async () => {
    await open({ title: "", text: "", url: "https://example.org/a" }, { learn_status: "never" });
    expect(control()).toBeNull();
  });

  it("is not offered on a note that is not on the server yet", async () => {
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    await screen.findByTestId("note-editor");
    expect(where()).toContain("/capture/new");
    expect(control()).toBeNull();
  });

  it("appears on a new note once it is saved, and follows it after a press", async () => {
    renderCapture(h, ["/capture/new"]);
    await signedIn();
    fireEvent.change(await screen.findByLabelText("Note"), { target: { value: "Met Ada" } });
    const button = await screen.findByRole("button", { name: "Learn from this note" });
    await waitFor(() => expect(button).toBeEnabled());
    const id = Array.from(h.server.notes.keys())[0]!;
    h.detailPatch[id] = { learn_status: "learning" };
    fireEvent.click(button);
    expect(await screen.findByRole("button", { name: "Learning…" })).toBeDisabled();
  });
});
