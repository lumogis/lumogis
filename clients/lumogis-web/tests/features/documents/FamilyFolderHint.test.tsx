// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { FamilyFolderHint } from "../../../src/features/documents/FamilyFolderHint";

const session = vi.hoisted(() => ({ role: "admin" }));
const getJson = vi.hoisted(() => vi.fn());
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client: { getJson }, user: { role: session.role } }),
}));

const UNDECIDED = { choice_pending: true, candidates: ["/data"] };

function show(familyWith: string[] = ["Ben"]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <FamilyFolderHint familyWith={familyWith} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("FamilyFolderHint", () => {
  beforeEach(() => {
    localStorage.clear();
    session.role = "admin";
    getJson.mockReset();
    getJson.mockResolvedValue(UNDECIDED);
  });

  it("offers an admin to choose a folder while nobody has decided", async () => {
    show();
    expect(await screen.findByText("Share a folder with the family.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Choose folder" })).toHaveAttribute(
      "href",
      "/settings/family-folder",
    );
  });

  it.each([
    ["the choice is made", { ...UNDECIDED, choice_pending: false }],
    ["there is no library folder", { ...UNDECIDED, candidates: [] }],
  ])("is hidden when %s", async (_name, answer) => {
    getJson.mockResolvedValue(answer);
    show();
    await waitFor(() => expect(getJson).toHaveBeenCalled());
    expect(screen.queryByTestId("family-folder-hint")).toBeNull();
  });

  it.each([
    ["a member", "user", ["Ben"]],
    ["nobody else sees Family", "admin", []],
  ])("does not even ask for the setting for %s", async (_name, role, familyWith) => {
    session.role = role;
    show(familyWith);
    await new Promise((r) => setTimeout(r, 20));
    expect(getJson).not.toHaveBeenCalled();
    expect(screen.queryByTestId("family-folder-hint")).toBeNull();
  });

  it("stays hidden after Not now, also after a reload", async () => {
    const first = show();
    await userEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(screen.queryByTestId("family-folder-hint")).toBeNull();
    first.unmount();
    getJson.mockClear();
    show();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("family-folder-hint")).toBeNull();
    expect(getJson).not.toHaveBeenCalled();
  });
});
