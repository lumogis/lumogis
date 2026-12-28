// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Phase 3.5 — AdminAuditView reverse error handling.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MemoryRouter } from "react-router-dom";
import { AdminAuditView, ChatRouteHiddenNote } from "../../../src/features/admin/AdminAuditView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("admin");
});

function auditResponse(): Response {
  return jsonResponse(200, {
    audit: [
      {
        id: 1,
        action_name: "test.action",
        connector: "test",
        mode: "DO",
        input_summary: null,
        result_summary: "ok",
        reverse_token: "tok-1",
        reverse_action: { name: "reverse" },
        executed_at: "2026-04-24T00:00:00Z",
        reversed_at: null,
        event_type: "action.executed",
        scope: "personal",
        source: "test/DO",
        description: "test.action via test",
      },
    ],
    total: 1,
    limit: 50,
    offset: 0,
  });
}

function setup(reverseResponse: Response) {
  const user = { id: "admin", email: "admin@home.lan", role: "admin" as const };
  const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/me")) return jsonResponse(200, user);
    if (url.includes("/api/v1/admin/users")) return jsonResponse(200, []);
    if (url.includes("/api/v1/audit?") && init?.method === "GET") return auditResponse();
    if (url.includes("/api/v1/audit/tok-1/reverse") && init?.method === "POST") return reverseResponse;
    return jsonResponse(404, { detail: "not found" });
  });
  const tokens = new AccessTokenStore();
  const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
  return { client, tokens, fetchImpl };
}

describe("AdminAuditView", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("invalidates the audit list after unknown reverse token", async () => {
    const { client, tokens, fetchImpl } = setup(
      jsonResponse(404, { detail: { error: "unknown_reverse_token" } }),
    );
    const user = userEvent.setup();

    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdminAuditView />
      </AuthProvider>,
    );
    await screen.findByRole("button", { name: /^reverse$/i });
    await user.click(screen.getByRole("button", { name: /^reverse$/i }));

    await waitFor(() => {
      const auditGets = fetchImpl.mock.calls.filter(
        (c) => String(c[0]).includes("/api/v1/audit?") && (c[1] as RequestInit)?.method === "GET",
      );
      expect(auditGets.length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(/reverse token not found/i);
  });

  it("keeps the audit row in place after retryable reverse_failed", async () => {
    const { client, tokens, fetchImpl } = setup(
      jsonResponse(400, { detail: { error: "reverse_failed", detail: "temporary" } }),
    );
    const user = userEvent.setup();

    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdminAuditView />
      </AuthProvider>,
    );
    await screen.findByRole("button", { name: /^reverse$/i });
    await user.click(screen.getByRole("button", { name: /^reverse$/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/^Reverse failed\./);
    });
    // The server's own words go to admins only, under the plain sentence.
    await userEvent.click(within(await screen.findByTestId("error-details")).getByText("Details for whoever looks after Lumogis"));
    expect(await screen.findByText(/temporary/)).toBeInTheDocument();
    const auditGets = fetchImpl.mock.calls.filter(
      (c) => String(c[0]).includes("/api/v1/audit?") && (c[1] as RequestInit)?.method === "GET",
    );
    expect(auditGets).toHaveLength(1);
    expect(screen.getByRole("button", { name: /^reverse$/i })).toBeInTheDocument();
  });

  it("renders the audit table with plain column headings and the shared table scroll region", async () => {
    const { client, tokens } = setup(jsonResponse(400, { detail: { error: "reverse_failed" } }));
    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdminAuditView />
      </AuthProvider>,
    );
    const table = await screen.findByRole("table");
    expect(table.parentElement).toHaveAttribute("data-slot", "table-container");
    expect(screen.getByRole("columnheader", { name: "What happened" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Test action" })).toBeInTheDocument();
  });

  it("uses shared household audit filters on the shared components", async () => {
    const { client, tokens } = setup(jsonResponse(400, { detail: { error: "reverse_failed" } }));
    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdminAuditView />
      </AuthProvider>,
    );
    const filters = await screen.findByTestId("audit-household-filters");
    expect(screen.getByRole("button", { name: /^live$/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^refresh$/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/how many to show/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/connected service filter/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/action type filter/i)).toBeInTheDocument();
    await waitFor(() => {
      expect(within(filters).getByRole("combobox", { name: /view as user/i })).toBeInTheDocument();
    });
  });

  it("keeps the raw codes in a Details row", async () => {
    const { client, tokens } = setup(jsonResponse(400, { detail: { error: "reverse_failed" } }));
    const user = userEvent.setup();
    render(
      <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
        <AdminAuditView />
      </AuthProvider>,
    );
    await user.click(await screen.findByRole("button", { name: /^details$/i }));
    expect(screen.getByText("action.executed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^hide$/i }));
    expect(screen.queryByText("action.executed")).toBeNull();
  });
});


describe("AdminAuditView — where chat answers were made (LUM-1038)", () => {
  it("the note says what is left out, what shows the counts and that a download still has it", () => {
    render(
      <MemoryRouter>
        <ChatRouteHiddenNote />
      </MemoryRouter>,
    );
    const note = screen.getByTestId("audit-chat-route-note");
    expect(note).toHaveTextContent("leaves out where this member's chat answers were made");
    expect(within(note).getByRole("link", { name: "What went online" })).toHaveAttribute(
      "href",
      "/settings/online?view=household",
    );
    expect(note).toHaveTextContent("A download of this member's data still includes it.");
  });
});
