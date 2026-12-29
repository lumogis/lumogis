// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-645 — EmailOrganizeSettings: opt-in toggles, non-Gmail steer, folder picker
// (excludes 'other'), save PATCH, and undo POST.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { EmailCleanupPass } from "../../../src/features/signals/EmailCleanupPass";
import { EmailOrganizeSettings } from "../../../src/features/signals/EmailOrganizeSettings";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const cat = (slug: string, label: string, parent = "", is_protected = false) => ({
  slug, label, parent, is_protected, enabled: true, is_custom: false, sort: 0, hint: "",
});
const TAX = {
  categories: [
    cat("family_personal", "People"),
    cat("admin", "Admin"),
    cat("updates", "Updates"),
    cat("promotional_bulk", "Offers"),
    cat("bills_finance", "Bills & finance", "admin"),
    cat("other", "Other", "family_personal", true),
  ],
};

const OFF = {
  organize_label: false,
  organize_label_categories: null,
  organize_folder: false,
  organize_folder_categories: [],
};

function renderView(fetchImpl: typeof fetch, labelVisible: boolean) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <EmailOrganizeSettings sourceId="src-1" labelVisible={labelVisible} />
    </AuthProvider>,
  );
}

function baseFetch(
  extra?: (u: string, init?: RequestInit) => Response | undefined,
  choices: () => unknown = () => OFF,
) {
  return vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const u = String(input);
    const hit = extra?.(u, init);
    if (hit) return hit;
    if (u.includes("/auth/me")) return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
    if (u.includes("/email-taxonomy")) return jsonResponse(200, TAX);
    if (u.endsWith("/organize")) return jsonResponse(200, choices());
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
}

describe("EmailOrganizeSettings", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("u1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  const NEEDS = /needs an AI model on this computer/;

  it("says so when Core has no model to sort with (LUM-1224)", async () => {
    renderView(baseFetch(undefined, () => ({ ...OFF, no_model: true })), true);
    expect(await screen.findByText(NEEDS)).toBeInTheDocument();
  });

  it("says nothing when Core has one", async () => {
    const fetchImpl = baseFetch(undefined, () => ({ ...OFF, no_model: false }));
    renderView(fetchImpl, true);
    await waitFor(() => expect(vi.mocked(fetchImpl).mock.calls.some((c) => String(c[0]).endsWith("/organize"))).toBe(true));
    await act(async () => {});
    expect(screen.queryByText(NEEDS)).toBeNull();
  });

  it("shows the label caveat on a non-Gmail provider once label is on", async () => {
    renderView(baseFetch(), false);
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    fireEvent.click(screen.getByRole("checkbox", { name: /labels in my mailbox/i }));
    await waitFor(() => expect(screen.getByTestId("label-caveat")).toBeInTheDocument());
  });

  it("offers one box per category with when it is filed, and none for People", async () => {
    let patched: unknown = null;
    const fetchImpl = baseFetch((u, init) => {
      if (u.includes("/organize") && init?.method === "PATCH") {
        patched = JSON.parse(String(init?.body));
        return jsonResponse(202, { updated: true, apply_to_existing: false });
      }
      return undefined;
    });
    renderView(fetchImpl, true);
    const files = await screen.findByTestId("folder-categories");
    await within(files).findByRole("checkbox", { name: /^Admin/ });
    expect(within(files).getAllByRole("checkbox")).toHaveLength(3);
    expect(files).toHaveTextContent("People: stays in your inbox");
    expect(within(files).getByRole("checkbox", { name: /^Admin/ })).toHaveAccessibleName(
      /filed when you mark it Done/,
    );
    expect(within(files).getByRole("checkbox", { name: /^Offers/ })).toHaveAccessibleName(
      /goes straight to its folder/,
    );
    fireEvent.click(within(files).getByRole("checkbox", { name: /^Admin/ }));
    fireEvent.click(within(files).getByRole("checkbox", { name: /^Updates/ }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(patched).toMatchObject({
        organize_folder: true,
        organize_folder_categories: ["admin/*", "updates/*"],
      }),
    );
  });

  it("shows an earlier single choice under its category, and drops People's", async () => {
    let patched: unknown = null;
    const fetchImpl = baseFetch(
      (u, init) => {
        if (u.includes("/organize") && init?.method === "PATCH") {
          patched = JSON.parse(String(init?.body));
          return jsonResponse(202, { updated: true, apply_to_existing: false });
        }
        return undefined;
      },
      () => ({
        ...OFF,
        organize_folder: true,
        organize_folder_categories: ["bills_finance", "admin", "family_personal"],
      }),
    );
    renderView(fetchImpl, true);
    const only = await screen.findByRole("checkbox", { name: "Only Bills & finance" });
    expect(only).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Only Admin mail without a label" })).toBeChecked();
    // Let the loaded choices settle into the form before pressing Save.
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(patched).toMatchObject({
        organize_folder: true,
        organize_folder_categories: ["bills_finance", "admin"],
      }),
    );
    // With the whole category ticked the narrower boxes are gone.
    fireEvent.click(screen.getByRole("checkbox", { name: /^Admin/ }));
    expect(screen.queryByRole("checkbox", { name: "Only Bills & finance" })).toBeNull();
  });

  it("Save PATCHes the organize opt-ins", async () => {
    let patched: unknown = null;
    const fetchImpl = baseFetch((u, init) => {
      if (u.includes("/organize") && init?.method === "PATCH") {
        patched = JSON.parse(String(init?.body));
        return jsonResponse(202, { updated: true, apply_to_existing: false });
      }
      return undefined;
    });
    renderView(fetchImpl, true);
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    fireEvent.click(screen.getByRole("checkbox", { name: /labels in my mailbox/i }));
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(patched).not.toBeNull());
    expect((patched as { organize_label: boolean }).organize_label).toBe(true);
  });

  it("Undo POSTs the reversal", async () => {
    let undone = false;
    const fetchImpl = baseFetch((u, init) => {
      if (u.includes("/organize/undo") && init?.method === "POST") {
        undone = true;
        return jsonResponse(202, { undo_pending: true, scope: "all" });
      }
      return undefined;
    });
    renderView(fetchImpl, true);
    // LUM-729 replaced the single "remove everything" button with a scoped undo,
    // because the folder-only put-back was previously unreachable. "all" is still
    // the default, so this button is still the same reversal.
    fireEvent.click(screen.getByRole("button", { name: /^Undo$/ }));
    await waitFor(() => expect(undone).toBe(true));
  });

  it("starts from the saved choices, and Save keeps them", async () => {
    let patched: unknown = null;
    const saved = {
      organize_label: true,
      organize_label_categories: ["bills_finance"],
      organize_folder: true,
      organize_folder_categories: ["promotional_bulk/*"],
    };
    const fetchImpl = baseFetch(
      (u, init) => {
        if (u.includes("/organize") && init?.method === "PATCH") {
          patched = JSON.parse(String(init?.body));
          return jsonResponse(202, { updated: true, apply_to_existing: false });
        }
        return undefined;
      },
      () => saved,
    );
    renderView(fetchImpl, true);
    // Save waits until the choices are there.
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    const labels = await screen.findByTestId("label-categories");
    expect(await within(labels).findByRole("checkbox", { name: /Bills/ })).toBeChecked();
    expect(within(labels).getByRole("checkbox", { name: /Offers/ })).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patched).toMatchObject(saved));
  });

  it("says when the saved choices did not load, and tries again", async () => {
    let fail = true;
    const fetchImpl = baseFetch((u) =>
      u.endsWith("/organize") && fail ? jsonResponse(500, {}) : undefined,
    );
    renderView(fetchImpl, true);
    expect(await screen.findByText(/Could not load your current choices/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(screen.queryByText(/Could not load your current choices/)).toBeNull();
  });

  it("follows a clean-up applied beside it with the box ticked", async () => {
    let choices: unknown = OFF;
    const job = {
      job_id: "job-1",
      state: "ready",
      kind: "window",
      progress: 1,
      proposals: [
        { category: "bills_finance", label: "Bills & finance", count: 1, label_visible: true, can_label: true, can_move: true },
      ],
    };
    const fetchImpl = baseFetch(
      (u, init) => {
        if (u.includes("/approve") && init?.method === "POST") {
          choices = { ...OFF, organize_label: true, organize_label_categories: ["bills_finance"] };
          return jsonResponse(202, { approved: 1 });
        }
        if (u.endsWith("/cleanup")) return jsonResponse(200, { job });
        return undefined;
      },
      () => choices,
    );
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <EmailOrganizeSettings sourceId="src-1" labelVisible />
        <EmailCleanupPass sourceId="src-1" labelVisible />
      </AuthProvider>,
    );
    const on = () => screen.getByRole("checkbox", { name: /labels in my mailbox/i });
    fireEvent.click(await screen.findByRole("checkbox", { name: "Label: Bills & finance" }));
    expect(on()).not.toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "Do the same with new mail from now on" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(on()).toBeChecked());
  });
});
