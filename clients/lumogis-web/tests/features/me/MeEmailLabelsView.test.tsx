// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-629 — MeEmailLabelsView: lists labels, adds one from its name, re-sorts,
// asks before turning off or deleting (LUM-993 plan B Pass 4).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MeEmailLabelsView } from "../../../src/features/me/MeEmailLabelsView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("u1");
});

const cat = (slug: string, label: string, parent = "", extra: Record<string, unknown> = {}) => ({
  slug, label, parent, enabled: true, is_custom: false, is_protected: false, sort: 0, hint: "", ...extra,
});
const DEFAULTS = {
  categories: [
    cat("family_personal", "People"),
    cat("admin", "Admin"),
    cat("updates", "Updates"),
    cat("school", "School", "admin", { hint: "from a school" }),
    cat("receipts", "Receipts", "admin", { is_custom: true }),
    cat("other", "Other", "family_personal", { is_protected: true }),
  ],
};

/** A fake API: records PUT bodies and reclassify calls. */
function fakeApi(rules: unknown[] = [], refuse = "") {
  const taxPuts: unknown[] = [];
  const rulePuts: unknown[] = [];
  const resorted: string[] = [];
  const saves: unknown[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const u = String(input);
    if (u.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (u.endsWith("/own-words/save")) {
      saves.push(JSON.parse(String(init?.body)));
      return jsonResponse(200, { rules: [] });
    }
    if (u.includes("/reclassify")) {
      resorted.push(u);
      return jsonResponse(200, { slug: "school", scanned: 3, moved: 1, failed: 0 });
    }
    if (u.includes("/email-classification-rules")) {
      if (init?.method === "PUT") rulePuts.push(JSON.parse(String(init.body)));
      return jsonResponse(200, { rules });
    }
    if (u.includes("/email-taxonomy")) {
      if (init?.method === "PUT") {
        taxPuts.push(JSON.parse(String(init.body)));
        if (refuse) return jsonResponse(422, { detail: { code: refuse } });
      }
      return jsonResponse(200, DEFAULTS);
    }
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  return { fetchImpl, taxPuts, rulePuts, resorted, saves };
}

async function openMenu(name: string) {
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("menu");
}

function renderView(fetchImpl: typeof fetch) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <MeEmailLabelsView />
    </AuthProvider>,
  );
}

describe("MeEmailLabelsView", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("shows each category with its labels, and People can't be turned off", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    expect(await screen.findByRole("button", { name: "Actions for School" })).toBeInTheDocument();
    expect(screen.getByText("Your own")).toBeInTheDocument();
    expect(screen.getByText("from a school")).toBeInTheDocument();
    expect(screen.getByText("Mail Lumogis isn't sure about goes here too.")).toBeInTheDocument();
    // "Other" is not a row of its own.
    expect(screen.queryByRole("button", { name: "Actions for Other" })).toBeNull();
    const people = await openMenu("Actions for People");
    expect(within(people).getAllByRole("menuitem").map((m) => m.textContent)).toEqual([
      "Rename",
      "What belongs here",
      "Add a label",
      "Re-sort unsure mail",
    ]);
  });

  it("adds a label in a category, making the internal name", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for Updates");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Add a label" }));
    fireEvent.change(screen.getByLabelText("New label in Updates"), { target: { value: "School" } });
    fireEvent.click(screen.getByRole("button", { name: "Add label" }));
    // "school" exists, so the new one is school_2.
    await waitFor(() =>
      expect(api.taxPuts).toContainEqual({
        categories: [{ slug: "school_2", label: "School", parent: "updates" }],
      }),
    );
  });

  it("adds a category", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    fireEvent.change(await screen.findByLabelText("Category name"), { target: { value: "Club" } });
    fireEvent.click(screen.getByRole("button", { name: "Add category" }));
    await waitFor(() =>
      expect(api.taxPuts).toContainEqual({ categories: [{ slug: "club", label: "Club", parent: "" }] }),
    );
  });

  it("moves a label to another category", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Move to another category" }));
    await userEvent.click(screen.getByRole("combobox", { name: "Move School to" }));
    await userEvent.click(await screen.findByRole("option", { name: "Updates" }));
    await userEvent.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() =>
      expect(api.taxPuts).toContainEqual({ categories: [{ slug: "school", parent: "updates" }] }),
    );
  });

  it("saves what belongs in a label", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "What belongs here" }));
    fireEvent.change(screen.getByLabelText("What belongs in School"), { target: { value: "the club" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.taxPuts).toContainEqual({ categories: [{ slug: "school", hint: "the club" }] }),
    );
  });

  it("says what to do when a category still has labels", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const api = fakeApi([], "category_has_labels");
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for Admin");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Turn off" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Turn off Admin?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn off" }));
    expect(await screen.findByText("Move or remove its labels first.")).toBeInTheDocument();
  });

  it("renames a label from its menu", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Rename" }));
    const input = await screen.findByLabelText("Rename School");
    fireEvent.change(input, { target: { value: "Kids' school" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.taxPuts).toContainEqual({ categories: [{ slug: "school", label: "Kids' school" }] }));
  });

  it("asks before turning a label off, and does nothing on Cancel", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    let menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Turn off" }));
    let dialog = await screen.findByRole("alertdialog", { name: "Turn off School?" });
    expect(within(dialog).getByText(/stays in Admin/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(api.taxPuts).toEqual([]);

    menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Turn off" }));
    dialog = await screen.findByRole("alertdialog", { name: "Turn off School?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Turn off" }));
    await waitFor(() => expect(api.taxPuts).toContainEqual({ categories: [{ slug: "school", enabled: false }] }));
  });

  it("deletes only your own labels, after asking", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const schoolMenu = await openMenu("Actions for School");
    expect(within(schoolMenu).queryByRole("menuitem", { name: "Delete" })).toBeNull();
    await userEvent.keyboard("{Escape}");
    const menu = await openMenu("Actions for Receipts");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete Receipts?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.taxPuts).toContainEqual({ deletes: ["receipts"] }));
  });

  it("re-sorts old mail for a label", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    const menu = await openMenu("Actions for School");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Re-sort old mail" }));
    await waitFor(() => expect(api.resorted.some((u) => u.includes("/email-taxonomy/school/reclassify"))).toBe(true));
  });

  it("shows rules as sentences and deletes one after asking", async () => {
    const rule = { rule_id: "r1", priority: 50, match: { subject_contains: ["invoice", "receipt"] }, category: "school", enabled: true };
    const api = fakeApi([rule]);
    renderView(api.fetchImpl);
    const sentence = "subject contains invoice, receipt → School";
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    const menu = await openMenu(`Actions for rule: ${sentence}`);
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Delete rule" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete this rule?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.rulePuts).toContainEqual({ rules: [] }));
  });

  it("keeps a rule made since the list was loaded when another is deleted", async () => {
    const rule = (rule_id: string, word: string) => ({ rule_id, priority: 50, match: { subject_contains: [word] }, category: "school", enabled: true });
    const rules = [rule("r1", "invoice")];
    const api = fakeApi(rules);
    renderView(api.fetchImpl);
    const sentence = "subject contains invoice → School";
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    rules.push(rule("moved_1", "trip")); // on the server only
    const menu = await openMenu(`Actions for rule: ${sentence}`);
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Delete rule" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete this rule?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.rulePuts).toEqual([{ rules: [rule("moved_1", "trip")] }]));
  });

  it("adds a message-text rule (LUM-630)", async () => {
    const api = fakeApi();
    renderView(api.fetchImpl);
    await screen.findByRole("button", { name: "Actions for School" });
    fireEvent.change(screen.getByLabelText("Message text contains"), { target: { value: "field trip" } });
    await userEvent.click(screen.getByRole("combobox", { name: "Rule label" }));
    await userEvent.click(await screen.findByRole("option", { name: "School" }));
    await userEvent.click(screen.getByRole("button", { name: "Add rule" }));
    await waitFor(() =>
      expect(api.saves).toContainEqual({
        categories: [],
        rules: [{ slug: "school", match: { body_contains: ["field trip"] } }],
      }),
    );
    // Added beside the others, not by writing the whole list again.
    expect(api.rulePuts).toEqual([]);
  });

  it("says so plainly when the labels cannot load", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const fetchImpl = vi.fn(async (input: RequestInfo) =>
      String(input).includes("/auth/me")
        ? jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" })
        : jsonResponse(500, { detail: "boom" }),
    ) as unknown as typeof fetch;
    renderView(fetchImpl);
    expect(
      await screen.findByText(/Lumogis couldn't load your labels\. Something went wrong on Lumogis's side/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/boom/)).not.toBeInTheDocument();
  });
});

describe("MeEmailLabelsView rules on and off", () => {
  const rule = (rule_id: string, enabled: boolean) => ({
    rule_id,
    priority: -20,
    match: { sender: ["office@school.example"] },
    category: "admin",
    enabled,
  });
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it.each([
    [false, "Turn on"],
    [true, "Turn off"],
  ])("a rule that is enabled=%s offers %s and switches only itself", async (enabled, action) => {
    const api = fakeApi([rule("moved_abc", enabled)]);
    renderView(api.fetchImpl);
    const row = (await screen.findByText("Made when you moved a mail")).closest("li") as HTMLElement;
    expect(within(row).queryByText("Off") !== null).toBe(!enabled);

    const menu = await openMenu("Actions for rule: from office@school.example → Admin");
    await userEvent.click(within(menu).getByRole("menuitem", { name: action }));

    await waitFor(() => {
      const call = vi
        .mocked(api.fetchImpl)
        .mock.calls.find(([, init]) => init?.method === "PATCH");
      expect(String(call?.[0])).toMatch(/email-classification-rules\/moved_abc$/);
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({ enabled: !enabled });
    });
    expect(api.rulePuts).toEqual([]);
  });
});
