// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1124: Settings → Text cleaner. The server computes the state, the buttons and the memory
// numbers; these tests check that the page follows them, asks before it posts, and keeps
// polling while Core restarts. Real turning on is proven by the backend and container tests.

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  TEXT_CLEANER_POLL_MS,
  type AdminTextCleanerStatus,
  type TextCleanerBlock,
  type TextCleanerState,
} from "../../../src/api/textCleaner";
import { AdminTextCleanerView } from "../../../src/features/admin/AdminTextCleanerView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { makeWorld, renderInApp } from "../models/modelsFixtures";

const BASE = "/api/v1/admin/text-cleaner";
const BUTTONS = ["Turn on", "Retry turn on", "Turn off", "Retry turn off"];

function status(state: TextCleanerState, over: Partial<AdminTextCleanerStatus> = {}): AdminTextCleanerStatus {
  const on = state === "off" || state === "start_failed";
  // Loading models counts as starting, and can be turned off (the server's own rule).
  const off = state !== "off" && state !== "stopping";
  const changing = state === "starting" || state === "stopping";
  return {
    state,
    install_kind: "release",
    turn_on: { available: on, block: on ? null : changing ? "busy" : "already_on" },
    turn_off: { available: off, block: off ? null : changing ? "busy" : "already_off" },
    failed_code: null,
    needs_memory_gb: 14,
    has_memory_gb: 32,
    ...over,
  };
}

const refused = (block: TextCleanerBlock, over: Partial<AdminTextCleanerStatus> = {}) =>
  status("off", { turn_on: { available: false, block }, ...over });

function mount(next: () => AdminTextCleanerStatus | Response | "down", post: () => Response = () => jsonResponse(500, {})) {
  const posts: Array<{ path: string; body: unknown }> = [];
  let gets = 0;
  const { fetchImpl } = makeWorld("admin", (url, method, body) => {
    if (!url.includes(BASE)) return null;
    if (method === "POST") {
      posts.push({ path: new URL(url, "http://localhost").pathname, body });
      return post();
    }
    gets += 1;
    const answer = next();
    if (answer === "down") throw new TypeError("Failed to fetch");
    return answer instanceof Response ? answer : jsonResponse(200, answer);
  });
  renderInApp(<AdminTextCleanerView />, fetchImpl, "/settings/text-cleaner");
  return { posts, gets: () => gets };
}

afterEach(() => vi.useRealTimers());

describe("AdminTextCleanerView", () => {
  it.each<[TextCleanerState, string, string[]]>([
    ["off", "The text cleaner is off.", ["Turn on"]],
    ["on", "The text cleaner is on.", ["Turn off"]],
    ["starting", "The text cleaner is starting. The first time can take several minutes.", ["Turn off"]],
    ["stopping", "The text cleaner is turning off.", []],
    ["start_failed", "The text cleaner could not be turned on.", ["Retry turn on", "Turn off"]],
    ["stop_failed", "The text cleaner could not be turned off.", ["Retry turn off"]],
    ["unreachable", "The text cleaner is on, but Lumogis cannot reach it.", ["Turn off"]],
  ])("%s: its headline and exactly its buttons", async (state, headline, buttons) => {
    mount(() => status(state));
    expect(await screen.findByText(headline)).toBeInTheDocument();
    expect(BUTTONS.filter((name) => screen.queryByRole("button", { name }) !== null)).toEqual(buttons);
    // The server says "busy" for the part's own change too; that is not another part's.
    expect(screen.queryByText(/Another part/)).toBeNull();
  });

  it("too little memory: says both numbers and has no button", async () => {
    mount(() => refused("low_memory", { has_memory_gb: 8 }));
    expect(
      await screen.findByText("The text cleaner needs a computer with 14 GB of memory. This one has 8 GB."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on" })).toBeNull();
  });

  it("memory it cannot read: says so and shows no invented number", async () => {
    mount(() => refused("memory_unknown", { has_memory_gb: null }));
    expect(await screen.findByText(/14 GB of memory, and Lumogis cannot read how much this one has/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("null");
  });

  it.each<[TextCleanerBlock, RegExp]>([
    ["checkout", /source checkout/],
    ["compose_too_old", /does not include the text cleaner/],
    ["stack_control_unreachable", /cannot reach its helper/],
    ["env_unwritable", /cannot change its settings file/],
    ["busy", /Another part is changing right now/],
  ])("block %s has its own sentence", async (block, text) => {
    mount(() => refused(block));
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  it("a failed start says why", async () => {
    mount(() => status("start_failed", { failed_code: "timeout" }));
    expect(await screen.findByText("It took too long, so Lumogis stopped waiting.")).toBeInTheDocument();
  });

  it("Turn on says the download, the memory and the restart first, and posts only after Yes", async () => {
    let on = false;
    const { posts } = mount(
      () => status(on ? "starting" : "off"),
      () => {
        on = true;
        return jsonResponse(202, { state: "starting" });
      },
    );
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("downloads about 2.5 GB");
    expect(dialog).toHaveTextContent("about 4 GB of memory");
    expect(dialog).toHaveTextContent("Lumogis restarts for a moment");
    expect(posts).toEqual([]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Yes, turn on" }));
    await screen.findByText(/The text cleaner is starting\. The first time/);
    expect(posts).toEqual([{ path: `${BASE}/enable`, body: {} }]);
  });

  it("Cancel posts nothing", async () => {
    const { posts } = mount(() => status("off"));
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(posts).toEqual([]);
  });

  it("Turn off asks first, then posts to disable", async () => {
    const { posts } = mount(
      () => status("on"),
      () => jsonResponse(202, { state: "stopping" }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Turn off" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Yes, turn off" }));
    await waitFor(() => expect(posts).toEqual([{ path: `${BASE}/disable`, body: {} }]));
  });

  it("a 409 busy shows its sentence and reads the status again", async () => {
    const { gets } = mount(
      () => status("off"),
      () => jsonResponse(409, { detail: "busy" }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Yes, turn on" }));
    expect(await screen.findByText(/Another part is starting or stopping/)).toBeInTheDocument();
    await waitFor(() => expect(gets()).toBeGreaterThanOrEqual(2));
  });

  it("keeps asking while it starts, through failed requests, and stops once it is on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const script = [status("starting"), "down", "down", status("on")] as const;
    let i = 0;
    const { gets } = mount(() => script[Math.min(i++, script.length - 1)]!);
    await screen.findByText(/The text cleaner is starting\. The first time/);
    await act(() => vi.advanceTimersByTimeAsync(TEXT_CLEANER_POLL_MS * 4));
    await screen.findByText("The text cleaner is on.");
    const settled = gets();
    await act(() => vi.advanceTimersByTimeAsync(TEXT_CLEANER_POLL_MS * 3));
    expect(gets()).toBe(settled);
  });
});
