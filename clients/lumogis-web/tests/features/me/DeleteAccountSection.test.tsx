// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Delete my account" on Settings → Profile (LUM-188). What the server deletes is proven in
// orchestrator/tests/integration/test_user_erasure_live.py; here only the page: the download is
// offered first, the password is needed, and a refusal keeps the member signed in.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { DeleteAccountSection } from "../../../src/features/me/DeleteAccountSection";
import { sharedItemsConsequence } from "../../../src/features/me/sharedItemsConsequence";
import { downloadBlob } from "../../../src/lib/downloadBlob";
import { jsonResponse } from "../../helpers/jsonResponse";

vi.mock("../../../src/lib/downloadBlob", () => ({ downloadBlob: vi.fn() }));

const DELETE = "/api/v1/me/delete-account";
const member = { id: "u1", email: "u@home.lan", role: "user" as const };

describe("DeleteAccountSection", () => {
  let originalFetch: typeof fetch;
  let logoutPosts: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    originalFetch = globalThis.fetch;
    logoutPosts = vi.fn(async () => jsonResponse(200, { ok: true }));
    globalThis.fetch = logoutPosts as unknown as typeof fetch;
    sessionStorage.clear();
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.clearAllMocks();
    sessionStorage.clear();
  });

  async function openDialog(answer: () => Response, me: object = member) {
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const u = String(input);
      if (u.includes(DELETE) && init?.method === "POST") return answer();
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, me);
      if (u.includes("/api/v1/me/shared-items")) return jsonResponse(200, { items: [{}, {}] });
      if (u.includes("/api/v1/me/export")) return new Response(new Uint8Array([1]), { status: 200 });
      return jsonResponse(404, {});
    });
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl: fetchImpl as unknown as typeof fetch });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <DeleteAccountSection />
      </AuthProvider>,
    );
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("delete-account-open"));
    await screen.findByTestId("delete-account-shared");
    const deletes = () => fetchImpl.mock.calls.filter((c) => String(c[0]).includes(DELETE));
    return { user, deletes };
  }

  it("tells an admin that their speakers stop answering, and a member nothing", async () => {
    await openDialog(() => jsonResponse(500, {}), { ...member, role: "admin" });
    expect(await screen.findByTestId("delete-account-speakers")).toHaveTextContent(
      "If you made a speaker token, those speakers stop answering until another admin makes a new one.",
    );
    cleanup();
    await openDialog(() => jsonResponse(500, {}));
    expect(screen.queryByTestId("delete-account-speakers")).toBeNull();
  });

  it("offers the download first and says what happens to shared items", async () => {
    const { user, deletes } = await openDialog(() => jsonResponse(500, {}));
    const download = screen.getByTestId("delete-account-export");
    await waitFor(() => expect(document.activeElement).toBe(download));
    await waitFor(() =>
      expect(screen.getByTestId("delete-account-shared")).toHaveTextContent("The 2 items you shared"),
    );
    await user.click(download);
    expect(await screen.findByRole("status")).toHaveTextContent("Download started");
    expect(downloadBlob).toHaveBeenCalledTimes(1);
    expect(deletes()).toHaveLength(0);
  });

  it("needs the password, sends it once, then signs out with the message", async () => {
    const { user, deletes } = await openDialog(() =>
      jsonResponse(200, { ok: true, receipt: { status: "complete" } }),
    );
    expect(screen.getByTestId("delete-account-confirm")).toBeDisabled();
    await user.type(screen.getByLabelText("Your password"), "my long password");
    await user.click(screen.getByTestId("delete-account-confirm"));

    await waitFor(() => expect(logoutPosts).toHaveBeenCalled());
    expect(deletes()).toHaveLength(1);
    expect(JSON.parse(String((deletes()[0][1] as RequestInit).body))).toEqual({
      current_password: "my long password",
    });
    expect(sessionStorage.getItem("lumogis_login_flash")).toBe("Your account and your data were deleted.");
  });

  it("says so when part of the data is still being removed", async () => {
    const { user } = await openDialog(() =>
      jsonResponse(200, { ok: true, receipt: { status: "partial" } }),
    );
    await user.type(screen.getByLabelText("Your password"), "my long password{Enter}");
    await waitFor(() =>
      expect(sessionStorage.getItem("lumogis_login_flash")).toMatch(/keeps trying until it is gone/),
    );
  });

  it.each([
    [403, "That password is not right"],
    [400, "You are the only admin"],
    [409, "INGEST_PATHS_OWNER_USER_ID"],
    [429, "Nothing was deleted"],
  ])("a %s explains itself and keeps the member signed in", async (status, text) => {
    const { user } = await openDialog(() => jsonResponse(status, { detail: "no" }));
    await user.type(screen.getByLabelText("Your password"), "x{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(logoutPosts).not.toHaveBeenCalled();
  });

  it.each([
    ["no answer", () => { throw new TypeError("network down"); }],
    ["a 500", () => jsonResponse(500, { detail: "Internal Server Error" })],
    ["a 503 from a proxy", () => jsonResponse(503, {})],
  ])("does not claim that nothing happened after %s", async (_name, answer: () => Response) => {
    const { user } = await openDialog(answer);
    await user.type(screen.getByLabelText("Your password"), "x{Enter}");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("could not tell whether your account was deleted");
    expect(alert).not.toHaveTextContent("Nothing was deleted");
  });
});

describe("sharedItemsConsequence", () => {
  it.each([
    [null, "Anything you shared"],
    [0, "You have not shared any documents"],
    [1, "The 1 item you shared with the household stays,"],
    [3, "The 3 items you shared with the household stay,"],
  ])("%s", (n, text) => {
    expect(sharedItemsConsequence(n)).toContain(text);
    expect(sharedItemsConsequence(n)).toContain("A project you shared stays too");
  });
});
