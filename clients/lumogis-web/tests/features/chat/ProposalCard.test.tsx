// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1212 — the cards under a prepared answer: nothing is written before a press, what the
// press writes, and what is left after No, a failure or a reload. What is prepared is Core's.

import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatProposal } from "../../../src/api/chat";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ProposalCard } from "../../../src/features/chat/ProposalCard";
import { jsonResponse } from "../../helpers/jsonResponse";
import { renderWithRouter } from "../../helpers/renderWithRouter";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { reminder } from "../reminders/fakeReminders";

const SOURCE = { kind: "document", title: "School letter.pdf", document_id: 7, quote: "The trip is on 18 March." } as const;
const REMINDER: ChatProposal = {
  kind: "reminder",
  source: SOURCE,
  state: "open",
  draft: {
    kind: "draft",
    id: "33333333-3333-4333-8333-333333333333",
    text: "Science Centre trip",
    date: "2027-03-16",
    time: "09:00",
    repeat: "none",
    every: 1,
    weekdays: [],
    timezone: "Australia/Brisbane",
    when: "Tuesday 16 March 2027 at 9:00",
    unsure: false,
  },
};
const LIST: Extract<ChatProposal, { kind: "list" }> = {
  kind: "list",
  source: { kind: "document", title: "Ricotta pancakes", document_id: 8 },
  state: "open",
  list_id: "todo.shopping",
  lists: [{ id: "todo.shopping", name: "Shopping" }],
  items: ["ricotta", "lemons", "vanilla"],
  left_out: ["eggs", "flour"],
};
const NOTE: ChatProposal = {
  kind: "note",
  source: { kind: "note", title: "Invoice", capture_id: "cap-1" },
  state: "open",
  id: "44444444-4444-4444-8444-444444444444",
  title: "Plumber",
  text: "Aqualine 0400 000 000",
  lines_dropped: 1,
};

const AUTOMATION: ChatProposal = {
  kind: "automation",
  source: { kind: "message", title: "" },
  state: "open",
  id: "55555555-5555-4555-8555-555555555555",
  automation: {
    start: { kind: "time", at: "23:00" },
    weekdays: [],
    actions: [{ domain: "light", service: "turn_off", entity_ids: ["light.kitchen"], data: {} }],
  },
  lines: { when: "Every day at 23:00", does: ["Turn off Kitchen light (Kitchen)"] },
};

interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown>;
}

/** Answers for writes by `"METHOD path"`; a function sees the body and may change over time. */
type Answers = Record<string, (body: Record<string, unknown>) => Response>;

function open(proposal: ChatProposal, answers: Answers = {}, temporary = false): Sent[] {
  const sent: Sent[] = [];
  const tokens = new AccessTokenStore();
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://x").pathname;
    const method = init?.method ?? "GET";
    const user = { id: "u1", email: "a@b.c", role: "user" };
    if (path.includes("/auth/refresh")) return jsonResponse(200, { access_token: "ax", token_type: "bearer", expires_in: 900, user });
    if (path.includes("/auth/me")) return jsonResponse(200, user);
    if (method === "GET") return jsonResponse(200, { due: [], coming_up: [], paused: [], can_ring: true });
    const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
    sent.push({ method, path, body });
    const answer = answers[`${method} ${path}`];
    if (answer) return answer(body);
    if (path.endsWith("/proposal")) return jsonResponse(200, { state: body.state });
    if (path === "/api/v1/me/reminders") return jsonResponse(201, reminder({ when: "Tuesday 16 March 2027 at 9:00" }));
    if (path === "/api/v1/captures") return jsonResponse(201, { capture_id: "new-note", status: "indexed" });
    return jsonResponse(200, { result: "added" });
  });
  renderWithRouter(
    <AuthProvider client={new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch })} tokens={tokens}>
      <ProposalCard proposal={proposal} conversationId={temporary ? null : "c1"} messageId={temporary ? null : "m1"} />
    </AuthProvider>,
  );
  return sent;
}

const STATE = "/api/v1/conversations/c1/messages/m1/proposal";
const states = (sent: Sent[]) => sent.filter((s) => s.path === STATE).map((s) => s.body.state);
const added = (sent: Sent[]) => sent.filter((s) => s.path.endsWith("/items")).map((s) => s.body.text);

beforeEach(() => seedSignedInDevice("u1"));
afterEach(() => vi.restoreAllMocks());

describe("reminder card", () => {
  it("offers No on the form of an unsure draft", async () => {
    const sent = open({ ...REMINDER, draft: { ...REMINDER.draft, unsure: true } } as ChatProposal);
    expect(await screen.findByLabelText("What")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "No" }));
    expect(screen.queryByTestId("reminder-card")).not.toBeInTheDocument();
    await waitFor(() => expect(states(sent)).toEqual(["declined"]));
  });

  it.each([false, true])("keeps the buttons still while saving (form: %s)", async (unsure) => {
    open({ ...REMINDER, draft: { ...REMINDER.draft, unsure } } as ChatProposal, {
      "POST /api/v1/me/reminders": () => new Promise<Response>(() => {}) as unknown as Response,
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Set reminder" }));
    expect(screen.getByRole("button", { name: "No" })).toBeDisabled();
    expect(screen.getByRole("button", { name: unsure ? "Cancel" : "Change" })).toBeDisabled();
  });

  it("shows what was read and writes only on the press", async () => {
    const sent = open(REMINDER);
    expect(await screen.findByRole("link", { name: "School letter.pdf" })).toHaveAttribute("href", "/documents/7");
    expect(screen.getByText("“The trip is on 18 March.”")).toBeInTheDocument();
    expect(sent).toEqual([]);
    await userEvent.setup().click(screen.getByRole("button", { name: "Set reminder" }));
    expect(await screen.findByText(/^Set\./)).toBeInTheDocument();
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(sent[0]).toMatchObject({ path: "/api/v1/me/reminders", body: { text: "Science Centre trip", date: "2027-03-16" } });
  });

  it("saves what the member changed", async () => {
    const sent = open(REMINDER);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Change" }));
    await user.clear(screen.getByLabelText("What"));
    await user.type(screen.getByLabelText("What"), "Pack the hat");
    await user.click(screen.getByRole("button", { name: "Set reminder" }));
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(sent[0]?.body).toMatchObject({ text: "Pack the hat" });
  });

  it("is not marked done when Core refuses the reminder", async () => {
    const sent = open(REMINDER, { "POST /api/v1/me/reminders": () => jsonResponse(429, { detail: { code: "too_many" } }) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Set reminder" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(states(sent)).toEqual([]);
  });

  it("is gone after No, which writes nothing but the answer", async () => {
    const sent = open(REMINDER);
    await userEvent.setup().click(await screen.findByRole("button", { name: "No" }));
    expect(screen.queryByTestId("reminder-card")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "School letter.pdf" })).not.toBeInTheDocument();
    await waitFor(() => expect(sent).toEqual([{ method: "PUT", path: STATE, body: { state: "declined" } }]));
  });
});

describe("after a reload", () => {
  it.each([
    ["reminder", REMINDER, "Reminder set"],
    ["list", LIST, "Added to Shopping"],
    ["note", NOTE, "Note saved"],
    ["automation", AUTOMATION, "Automation saved"],
  ] as const)("a done %s card is one line without buttons", async (_kind, proposal, line) => {
    open({ ...proposal, state: "done" });
    expect(await screen.findByTestId("proposal-done")).toHaveTextContent(line);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("list card", () => {
  it("shows what may be there already unticked, and adds it when ticked", async () => {
    const sent = open({ ...LIST, items: ["ricotta"], maybe: ["green tea"] });
    const user = userEvent.setup();
    const tea = await screen.findByRole("checkbox", { name: /green tea/ });
    expect(tea).not.toBeChecked();
    expect(screen.getByText("Maybe there already")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add 1 to Shopping" })).toBeInTheDocument();
    await user.click(tea);
    await user.click(screen.getByRole("button", { name: "Add 2 to Shopping" }));
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(added(sent)).toEqual(["ricotta", "green tea"]);
  });

  it("says what to do when every item may be there already", () => {
    open({ ...LIST, items: [], maybe: ["green tea"] });
    expect(screen.getByRole("checkbox", { name: /green tea/ })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Tick what to add" })).toBeDisabled();
  });

  it("sends the ticked items one at a time, after the press", async () => {
    const sent = open(LIST);
    const user = userEvent.setup();
    expect(await screen.findByText("Left out: eggs, flour (you have them or they are on the list)")).toBeInTheDocument();
    expect(screen.getByText(/Something can be missing\./)).toHaveTextContent("Check this against Ricotta pancakes.");
    await user.click(screen.getByRole("checkbox", { name: "vanilla" }));
    expect(sent).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Add 2 to Shopping" }));
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(added(sent)).toEqual(["ricotta", "lemons"]);
    expect(screen.getByText("Added to Shopping.", { exact: false })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add|no/i })).not.toBeInTheDocument();
  });

  it("keeps a failed item ticked and tries only that one again; an unsure one is unticked", async () => {
    let lemons = 0;
    const sent = open(LIST, {
      "POST /api/v1/lists/todo.shopping/items": (body) => {
        if (body.text === "lemons" && ++lemons === 1) return jsonResponse(503, { detail: { code: "house_busy" } });
        if (body.text === "vanilla") return jsonResponse(504, { detail: { code: "list_write_unknown" } });
        return jsonResponse(200, { result: "added" });
      },
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add 3 to Shopping" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Home Assistant is busy.");
    expect(screen.getByText("May be on the list already, please check")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "vanilla" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "lemons" })).toBeChecked();
    expect(screen.queryByRole("button", { name: "No" })).not.toBeInTheDocument();
    expect(states(sent)).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(added(sent)).toEqual(["ricotta", "lemons", "vanilla", "lemons"]);
  });

  it("offers no empty add when all that is left is unsure", async () => {
    const sent = open(LIST, {
      "POST /api/v1/lists/todo.shopping/items": () => jsonResponse(504, { detail: { code: "list_write_unknown" } }),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Add 3 to Shopping" }));
    await waitFor(() => expect(screen.getAllByText("May be on the list already, please check")).toHaveLength(3));
    expect(screen.queryByRole("button", { name: /^Add/ })).not.toBeInTheDocument();
    expect(states(sent)).toEqual([]);
  });

  it("asks which list when Core named none", async () => {
    const sent = open({ ...LIST, list_id: null, lists: [...LIST.lists, { id: "todo.work", name: "Work" }] });
    const user = userEvent.setup();
    expect(await screen.findByRole("button", { name: "Add 3 items" })).toBeDisabled();
    await user.click(screen.getByRole("combobox", { name: "List" }));
    await user.click(await screen.findByRole("option", { name: "Work" }));
    await user.click(screen.getByRole("button", { name: "Add 3 to Work" }));
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(sent[0]?.path).toBe("/api/v1/lists/todo.work/items");
  });
});

describe("note card", () => {
  it("saves the changed text once under the card's id", async () => {
    const sent = open(NOTE);
    const user = userEvent.setup();
    expect(await screen.findByText(/I left out 1 line/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Note"), " ask for Sam");
    expect(sent).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Save note" }));
    expect(await screen.findByRole("link", { name: "Open the note" })).toHaveAttribute("href", "/capture/new-note");
    expect(screen.queryByRole("button", { name: "Save note" })).not.toBeInTheDocument();
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(sent[0]?.body).toMatchObject({ client_id: NOTE.kind === "note" ? NOTE.id : "", title: "Plumber", text: "Aqualine 0400 000 000 ask for Sam" });
  });

  it("says so when another version is saved, keeps the text and links the note", async () => {
    open(NOTE, {
      "POST /api/v1/captures": (body) =>
        body.text === undefined
          ? jsonResponse(200, { capture_id: "old-note", status: "indexed" })
          : jsonResponse(409, { detail: { error: "idempotency_key_conflict" } }),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Save note" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "A version of this note is saved already. Your later changes are not.",
    );
    expect(screen.getByRole("link", { name: "Open the note" })).toHaveAttribute("href", "/capture/old-note");
    expect(screen.getByLabelText("Note")).toHaveValue("Aqualine 0400 000 000");
  });

  it("in a temporary chat saves and tells the state route nothing", async () => {
    const sent = open(NOTE, {}, true);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Save note" }));
    await screen.findByText("Saved.", { exact: false });
    expect(sent.map((s) => s.path)).toEqual(["/api/v1/captures"]);
  });
});

describe("automation card", () => {
  const SAVE = "POST /api/v1/house/automations";
  const press = async () => userEvent.setup().click(await screen.findByRole("button", { name: "Save automation" }));

  it("shows when and what, and sends back exactly that on the press", async () => {
    const sent = open(AUTOMATION, { [SAVE]: () => jsonResponse(200, { result: "saved" }) });
    expect(await screen.findByText("Every day at 23:00")).toBeInTheDocument();
    expect(screen.getByText("Turn off Kitchen light (Kitchen)")).toBeInTheDocument();
    expect(sent).toEqual([]);
    await press();
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. You can change or delete it in Home Assistant.");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    await waitFor(() => expect(states(sent)).toEqual(["done"]));
    expect(sent[0]?.body).toEqual({ id: AUTOMATION.id, automation: AUTOMATION.automation, lines: AUTOMATION.lines });
  });

  it.each([
    [409, "changed", "Something changed in your home since this card was made. Ask again. Nothing was saved."],
    [409, "component_missing", "Home Assistant needs the newer Lumogis component. Nothing was saved."],
    [409, "house_not_connected", "Home Assistant isn't connected. Nothing was saved."],
    [409, "off_limits", "Locks, alarms and garage, gate and door openers are off limits, also in automations. Nothing was saved."],
    [409, "refused", "Home Assistant didn't accept this automation. Nothing was saved."],
    [409, "not_editable", "Lumogis can't add to your automations file, or Home Assistant doesn't load it. Nothing was saved."],
    [422, undefined, "This card can't be saved. Ask again. Nothing was saved."],
    [429, "rate_limited", "Too many tries. Wait a minute and press again."],
    [503, "home_assistant_unreachable", "I couldn't reach Home Assistant just now. Nothing was saved."],
    [503, "house_busy", "Your home is busy just now. Try again in a moment."],
    [409, "not_fetched", "Home Assistant couldn't reach Lumogis. Press again."],
    [504, "save_unknown", "I'm not sure it was saved. Press again: it is never saved twice."],
    [500, undefined, "I couldn't save it just now. Press again."],
  ] as const)("says what happened for %i %s, and can be pressed again", async (status, code, sentence) => {
    const sent = open(AUTOMATION, { [SAVE]: () => jsonResponse(status, code ? { detail: { code } } : {}) });
    await press();
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect(screen.getByRole("button", { name: "Save automation" })).toBeEnabled();
    expect(states(sent)).toEqual([]);
  });

  it("is gone after No, which saves nothing", async () => {
    const sent = open(AUTOMATION);
    await userEvent.setup().click(await screen.findByRole("button", { name: "No" }));
    expect(screen.queryByTestId("proposal-automation")).not.toBeInTheDocument();
    await waitFor(() => expect(sent).toEqual([{ method: "PUT", path: STATE, body: { state: "declined" } }]));
  });
});
