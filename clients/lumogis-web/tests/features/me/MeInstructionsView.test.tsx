// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// LUM-1018 — "How Lumogis answers you". What Core does with the text (adds it to the system
// prompt of this member's chats only) is proved in pytest (test_chat_member_instructions,
// test_member_instructions_answer); this file proves the form.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import type { MemberInstructions } from "../../../src/api/memberInstructions";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MeInstructionsView } from "../../../src/features/me/MeInstructionsView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const feedback = vi.hoisted(() => ({ saved: vi.fn(), done: vi.fn() }));
vi.mock("../../../src/copy/feedback", () => ({
  notifySaved: feedback.saved,
  notifyRemoved: vi.fn(),
  notifyDone: feedback.done,
  notifyError: vi.fn(),
}));

function stored(over: Partial<MemberInstructions> = {}): MemberInstructions {
  return {
    about_you: "",
    answer_style: "",
    enabled: true,
    active: false,
    limits: { about_you: 1000, answer_style: 1000 },
    updated_at: null,
    ...over,
  };
}

interface Opts {
  get?: () => Response;
  put?: (body: Record<string, unknown>) => Response;
}

function mount(opts: Opts = {}) {
  const puts: Array<Record<string, unknown>> = [];
  let gets = 0;
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (url.includes("/api/v1/me/instructions")) {
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        puts.push(body);
        return (opts.put ?? ((b) => jsonResponse(200, stored({ ...(b as Partial<MemberInstructions>), active: true }))))(body);
      }
      gets += 1;
      return (opts.get ?? (() => jsonResponse(200, stored())))();
    }
    return jsonResponse(404, {});
  });
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
  render(
    <MemoryRouter>
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <MeInstructionsView />
      </AuthProvider>
    </MemoryRouter>,
  );
  return { puts, gets: () => gets };
}

describe("MeInstructionsView", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    feedback.saved.mockClear();
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("W1 loads the stored values into the two boxes and the switch", async () => {
    mount({ get: () => jsonResponse(200, stored({ about_you: "I am a nurse", answer_style: "Be brief", enabled: false, active: false })) });
    expect(await screen.findByLabelText("About you")).toHaveValue("I am a nurse");
    expect(screen.getByLabelText("How Lumogis should answer")).toHaveValue("Be brief");
    expect(screen.getByRole("switch", { name: "Use these in my chats" })).not.toBeChecked();
  });

  it("W2 the counters follow what is typed", async () => {
    mount();
    const about = await screen.findByLabelText("About you");
    expect(screen.getByText("0 / 1,000", { selector: "#about-you-count" })).toBeTruthy();
    await userEvent.type(about, "hello");
    expect(document.getElementById("about-you-count")).toHaveTextContent("5 / 1,000");
    expect(document.getElementById("answer-style-count")).toHaveTextContent("0 / 1,000");
  });

  it("W3 over 1,000 characters: red counter, message, Save disabled, nothing sent", async () => {
    const { puts } = mount();
    const about = (await screen.findByLabelText("About you")) as HTMLTextAreaElement;
    await userEvent.click(about);
    await userEvent.paste("x".repeat(1001));
    expect(document.getElementById("about-you-count")).toHaveTextContent("1,001 / 1,000 (too long)");
    expect(document.getElementById("about-you-count")).toHaveClass("text-destructive");
    expect(screen.getByRole("alert")).toHaveTextContent("Too long: keep each box to 1,000 characters.");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(puts).toEqual([]);
  });

  it("W4 counts code points: 1,000 emoji are allowed", async () => {
    mount();
    const about = await screen.findByLabelText("About you");
    await userEvent.click(about);
    await userEvent.paste("😀".repeat(1000));
    expect(document.getElementById("about-you-count")).toHaveTextContent("1,000 / 1,000");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("W5 the switch only changes the form: nothing is sent until Save, then enabled:false goes with the text", async () => {
    const { puts } = mount({ get: () => jsonResponse(200, stored({ about_you: "a", answer_style: "b", active: true })) });
    const sw = await screen.findByRole("switch", { name: "Use these in my chats" });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled(); // nothing changed yet
    await userEvent.click(sw);
    expect(sw).not.toBeChecked();
    expect(puts).toEqual([]);
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toEqual([{ about_you: "a", answer_style: "b", enabled: false }]));
  });

  it("W6 Save sends all three fields and confirms with a Saved toast; Save is off again until the next edit", async () => {
    const { puts } = mount();
    await userEvent.type(await screen.findByLabelText("About you"), "I am a nurse");
    await userEvent.type(screen.getByLabelText("How Lumogis should answer"), "Be brief");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toEqual([{ about_you: "I am a nurse", answer_style: "Be brief", enabled: true }]));
    await waitFor(() => expect(feedback.saved).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("About you"), "!");
  });

  it("text typed while a save is in flight is kept, not reported as saved", async () => {
    let release: (r: Response) => void = () => {};
    const gate = new Promise<Response>((r) => (release = r));
    const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
      if (url.includes("/api/v1/me/instructions") && init?.method === "PUT") return gate;
      if (url.includes("/api/v1/me/instructions")) return jsonResponse(200, stored());
      return jsonResponse(404, {});
    });
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
    render(
      <MemoryRouter>
        <AuthProvider client={client} tokens={store} skipRefreshOnMount>
          <MeInstructionsView />
        </AuthProvider>
      </MemoryRouter>,
    );
    const about = await screen.findByLabelText("About you");
    await userEvent.type(about, "one");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await userEvent.type(about, " two"); // typed while the PUT is pending
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled(); // still one save at a time
    release(jsonResponse(200, stored({ about_you: "one", active: true })));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(about).toHaveValue("one two");
    expect(feedback.saved).not.toHaveBeenCalled();
  });

  it("W7 a server 422 says too long; any other failure says nothing was changed", async () => {
    mount({ put: () => jsonResponse(422, { detail: [{ type: "string_too_long", loc: ["body", "about_you"], msg: "x" }] }) });
    await userEvent.type(await screen.findByLabelText("About you"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Too long: keep each box to 1,000 characters.")).toBeTruthy();
  });

  it("W7 a 500 shows the save-failed message", async () => {
    mount({ put: () => jsonResponse(500, { detail: "member_instructions_update_failed" }) });
    await userEvent.type(await screen.findByLabelText("About you"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Lumogis couldn't save your instructions. Nothing was changed.")).toBeTruthy();
  });

  it("W8 a loading state, then an error with Retry (also when the 500 has no detail)", async () => {
    let n = 0;
    mount({
      get: () => {
        n += 1;
        return n === 1 ? new Response("boom", { status: 500 }) : jsonResponse(200, stored({ about_you: "back" }));
      },
    });
    expect(screen.getByText("Loading your instructions…")).toBeTruthy();
    expect(await screen.findByText("Lumogis couldn't load your instructions.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("About you")).toHaveValue("back");
  });

  it("W9 the privacy paragraph names the admin download and the online service, and links to Online or local AI", async () => {
    mount();
    await screen.findByLabelText("About you");
    const text = document.body.textContent ?? "";
    expect(text).toContain("Other members can't see these.");
    expect(text).not.toContain("Only you");
    expect(text).toContain("a household admin can include them when downloading your data for you");
    expect(text).toContain("they are sent to that service with your message");
    expect(screen.getByRole("link", { name: "Online or local AI" })).toHaveAttribute("href", "/settings/privacy");
  });

  it("W13 the boxes carry no maxLength (a browser counts UTF-16 units) and show an example line", async () => {
    mount();
    for (const label of ["About you", "How Lumogis should answer"]) {
      const box = await screen.findByLabelText(label);
      expect(box.hasAttribute("maxlength")).toBe(false);
      const example = document.getElementById(box.getAttribute("aria-describedby")!);
      expect(example?.textContent).toMatch(/^For example: /);
    }
    expect(screen.getByRole("switch", { name: "Use these in my chats" }).getAttribute("aria-describedby")).toBeTruthy();
  });

  it("renders no heading level 1 (the Settings layout owns it)", async () => {
    mount();
    await screen.findByLabelText("About you");
    expect(screen.queryAllByRole("heading", { level: 1 })).toEqual([]);
  });
});
