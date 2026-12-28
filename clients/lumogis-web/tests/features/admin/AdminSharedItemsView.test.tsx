// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-584 — AdminSharedItemsView: admin can review + retract household shares;
// the affordance mirrors the server admin gate (never renders for a member),
// names the owner in the confirm, and surfaces errors.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminSharedItemsView } from "../../../src/features/admin/AdminSharedItemsView";
import { jsonResponse } from "../../helpers/jsonResponse";

const ADMIN = { id: "carol", email: "carol@home.lan", role: "admin" as const };
const MEMBER = { id: "bob", email: "bob@home.lan", role: "user" as const };

const ITEMS = [
  { resource_type: "files", resource_id: "42", source_owner_id: "bob", label: "insurance.pdf" },
  { resource_type: "notes", resource_id: "n-1", source_owner_id: "bob", label: "grocery list" },
];

function setup(opts: { me: typeof ADMIN | typeof MEMBER; deleteStatus?: number; items?: unknown[]; transferStatus?: number; deleteDetail?: object }) {
  const deleteStatus = opts.deleteStatus ?? 200;
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, opts.me);
    if (url.includes("/api/v1/admin/shared-items") && init?.method === "DELETE") {
      if (deleteStatus >= 400) {
        return jsonResponse(deleteStatus, {
          detail: opts.deleteDetail ?? {
            error: "unshare_incomplete",
            message: "Couldn't fully unshare — please retry.",
          },
        });
      }
      return jsonResponse(200, {
        resource_type: "files",
        resource_id: "42",
        source_owner_id: "bob",
        unshared: true,
      });
    }
    if (url.endsWith("/transfer")) {
      return opts.transferStatus
        ? jsonResponse(opts.transferStatus, {
            detail: { error: "transfer_incomplete", message: "The transfer stopped half way." },
          })
        : jsonResponse(200, {});
    }
    if (url.includes("/api/v1/admin/users")) return jsonResponse(200, [{ ...MEMBER, disabled: false }]);
    if (url.includes("/api/v1/admin/shared-items")) return jsonResponse(200, { items: opts.items ?? ITEMS });
    return jsonResponse(404, { detail: "not found" });
  });
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  return { client, tokens, fetchImpl };
}

function renderView(client: ApiClient, tokens: AccessTokenStore) {
  return render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      <AdminSharedItemsView />
    </AuthProvider>,
  );
}

describe("AdminSharedItemsView", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("lists household shares and force-unshares after an owner-named confirm", async () => {
    const { client, tokens, fetchImpl } = setup({ me: ADMIN });
    const ev = userEvent.setup();
    renderView(client, tokens);

    // Rows render for the admin.
    await screen.findByTestId("admin-shared-items");
    expect(await screen.findByText("insurance.pdf")).toBeInTheDocument();
    expect(screen.getByText("grocery list")).toBeInTheDocument();

    // Stop sharing → confirm naming the owner.
    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Stop sharing" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent(/stop sharing bob's document\?/i);

    // Confirm → DELETE to the admin route with the source pk.
    await ev.click(within(confirm).getByRole("button", { name: "Stop sharing" }));
    await waitFor(() => {
      const del = fetchImpl.mock.calls.filter(
        (c) =>
          String(c[0]).includes("/api/v1/admin/shared-items/files/42") &&
          (c[1] as RequestInit)?.method === "DELETE",
      );
      expect(del.length).toBe(1);
    });
    // List refetched after success (initial GET + invalidation GET ≥ 2).
    await waitFor(() => {
      const gets = fetchImpl.mock.calls.filter(
        (c) =>
          String(c[0]).endsWith("/api/v1/admin/shared-items") &&
          (c[1] as RequestInit)?.method === "GET",
      );
      expect(gets.length).toBeGreaterThanOrEqual(2);
    });
  });

  it("never renders the affordance for a non-admin member (mirrors the server gate)", async () => {
    const { client, tokens, fetchImpl } = setup({ me: MEMBER });
    renderView(client, tokens);

    // Once the member's identity resolves, the view returns null — nothing shown,
    // and crucially it never fetches the household shared-items list.
    await waitFor(() => expect(screen.queryByTestId("admin-shared-items")).toBeNull());
    const listGets = fetchImpl.mock.calls.filter(
      (c) =>
        String(c[0]).endsWith("/api/v1/admin/shared-items") &&
        (c[1] as RequestInit)?.method === "GET",
    );
    expect(listGets.length).toBe(0);
  });

  it("surfaces an error when the retract fails", async () => {
    const { client, tokens } = setup({ me: ADMIN, deleteStatus: 500 });
    const ev = userEvent.setup();
    renderView(client, tokens);

    await screen.findByText("insurance.pdf");
    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Stop sharing" }));
    await ev.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Stop sharing" }));

    // The human-authored message is surfaced, not the raw {"detail":{…}} blob.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn't fully unshare — please retry.");
    expect(alert.textContent ?? "").not.toContain("unshare_incomplete");
    // The raw body is for admins only, under the sentence, in the collapsed details.
    await ev.click(within(await screen.findByTestId("error-details")).getByText("Details for whoever looks after Lumogis"));
    expect(await screen.findByText(/unshare_incomplete/)).toBeInTheDocument();
  });

  it("on a 409 says the list was outdated and fetches it again", async () => {
    const sentence =
      "The member who shared this has been deleted, so nothing was removed. Check the list again.";
    const { client, tokens, fetchImpl } = setup({
      me: ADMIN,
      deleteStatus: 409,
      deleteDetail: { error: "shared_item_changed", message: sentence },
    });
    const ev = userEvent.setup();
    renderView(client, tokens);
    const listGets = () =>
      fetchImpl.mock.calls.filter(
        (c) => String(c[0]).endsWith("/api/v1/admin/shared-items") && (c[1] as RequestInit)?.method === "GET",
      ).length;

    await screen.findByText("insurance.pdf");
    expect(listGets()).toBe(1);
    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Stop sharing" }));
    await ev.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Stop sharing" }));

    await waitFor(() => expect(listGets()).toBe(2));
    expect(screen.getByRole("alert")).toHaveTextContent(sentence);
  });

  it("Cancel in the confirm dialog retracts nothing", async () => {
    const { client, tokens, fetchImpl } = setup({ me: ADMIN });
    const ev = userEvent.setup();
    renderView(client, tokens);

    await screen.findByText("insurance.pdf");
    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Stop sharing" }));
    await ev.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(
      fetchImpl.mock.calls.filter((c) => (c[1] as RequestInit)?.method === "DELETE"),
    ).toHaveLength(0);
  });

  it("offers to delete, not to stop sharing, what a former member left (LUM-188)", async () => {
    const { client, tokens, fetchImpl } = setup({
      me: ADMIN,
      items: [{ ...ITEMS[0], source_owner_id: "gone", owner_deleted: true }],
    });
    const ev = userEvent.setup();
    renderView(client, tokens);
    expect(await screen.findByText("a former member")).toBeInTheDocument();
    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("Delete a former member's document?");
    expect(confirm).toHaveTextContent("there is no other copy");
    await ev.click(within(confirm).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(fetchImpl.mock.calls.some((c) => (c[1] as RequestInit | undefined)?.method === "DELETE")).toBe(true),
    );
  });

  it("says why a former member's library document cannot be given away", async () => {
    const { client, tokens } = setup({
      me: ADMIN,
      items: [
        { ...ITEMS[0], owner_deleted: true, can_transfer: false },
        { ...ITEMS[1], owner_deleted: true, can_transfer: false },
      ],
    });
    renderView(client, tokens);
    expect(await screen.findAllByText(/follows its file in a library folder/)).toHaveLength(1);
  });

  it.each([
    [undefined, null],
    [500, "The transfer stopped half way."],
  ])("gives a former member's item to a chosen member (answer %s)", async (transferStatus, error) => {
    const { client, tokens, fetchImpl } = setup({
      me: ADMIN,
      transferStatus,
      items: [
        { ...ITEMS[0], owner_deleted: true, can_transfer: true },
        { ...ITEMS[1], owner_deleted: true, can_transfer: false },
      ],
    });
    const ev = userEvent.setup();
    renderView(client, tokens);
    await ev.click(await screen.findByRole("button", { name: "More actions for grocery list" }));
    await screen.findByRole("menuitem", { name: "Delete" });
    expect(screen.queryByRole("menuitem", { name: "Give to someone…" })).toBeNull();
    await ev.keyboard("{Escape}");

    await ev.click(screen.getByRole("button", { name: "More actions for insurance.pdf" }));
    await ev.click(await screen.findByRole("menuitem", { name: "Give to someone…" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("button", { name: "Give" })).toBeDisabled();
    await ev.click(await within(dialog).findByRole("combobox", { name: "User" }));
    await ev.click(await screen.findByRole("option", { name: /bob@home.lan/ }));
    await ev.click(within(dialog).getByRole("button", { name: "Give" }));

    if (error) expect(await within(dialog).findByRole("alert")).toHaveTextContent(error);
    else await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const sent = fetchImpl.mock.calls.find((c) => String(c[0]).endsWith("/files/42/transfer"));
    expect(JSON.parse(String((sent?.[1] as RequestInit).body))).toEqual({ user_id: "bob" });
  });
});
