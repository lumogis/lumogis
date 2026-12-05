// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { ErrorDetails } from "../../../src/components/page/ErrorDetails";
import { ViewerRoleProvider } from "../../../src/components/page/viewerRole";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("ErrorDetails", () => {
  it("renders nothing for a member", () => {
    render(
      <ViewerRoleProvider isAdmin={false}>
        <ErrorDetails details="HTTP 500" />
      </ViewerRoleProvider>,
    );
    expect(screen.queryByTestId("error-details")).toBeNull();
  });

  it("renders nothing with no provider at all", () => {
    render(<ErrorDetails details="HTTP 500" />);
    expect(screen.queryByTestId("error-details")).toBeNull();
  });

  it("renders nothing for null or empty details", () => {
    const { rerender } = render(
      <ViewerRoleProvider isAdmin>
        <ErrorDetails details={null} />
      </ViewerRoleProvider>,
    );
    expect(screen.queryByTestId("error-details")).toBeNull();
    rerender(
      <ViewerRoleProvider isAdmin>
        <ErrorDetails details="" />
      </ViewerRoleProvider>,
    );
    expect(screen.queryByTestId("error-details")).toBeNull();
  });

  it("shows a collapsed disclosure to an admin, with a Copy button that reads Copied", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    render(
      <ViewerRoleProvider isAdmin>
        <ErrorDetails details={"HTTP 503\ncode: x"} />
      </ViewerRoleProvider>,
    );
    expect(screen.getByTestId("error-details")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Details for whoever looks after Lumogis"));
    const pre = await screen.findByText(/HTTP 503/);
    expect(pre.tagName).toBe("PRE");
    expect(pre).toHaveClass("break-all");
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith("HTTP 503\ncode: x");
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  it("has no Copy button when the clipboard API is missing", async () => {
    vi.stubGlobal("navigator", { ...navigator, clipboard: undefined });
    render(
      <ViewerRoleProvider isAdmin>
        <ErrorDetails details="HTTP 500" />
      </ViewerRoleProvider>,
    );
    fireEvent.click(screen.getByText("Details for whoever looks after Lumogis"));
    expect(await screen.findByText("HTTP 500")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  });

  describe("wired through the real AuthProvider", () => {
    function mount(role: "admin" | "user") {
      seedSignedInDevice("u1");
      const tokens = new AccessTokenStore();
      const user = { id: "u1", email: "u@home.lan", role };
      const fetchImpl = vi.fn(async (input: RequestInfo) =>
        String(input).includes("/api/v1/auth/me") ? jsonResponse(200, user) : jsonResponse(404, { detail: "no" }),
      );
      const client = new ApiClient({ tokens, fetchImpl: fetchImpl as unknown as typeof fetch });
      return render(
        <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
          <ErrorDetails details="HTTP 500" />
          <span data-testid="ready">ready</span>
        </AuthProvider>,
      );
    }
    it("an admin sees the details", async () => {
      mount("admin");
      await waitFor(() => expect(screen.getByTestId("error-details")).toBeInTheDocument());
    });
    it("a member does not", async () => {
      mount("user");
      await waitFor(() => expect(screen.getByTestId("ready")).toBeInTheDocument());
      await new Promise((r) => setTimeout(r, 30));
      expect(screen.queryByTestId("error-details")).toBeNull();
    });
  });
});
