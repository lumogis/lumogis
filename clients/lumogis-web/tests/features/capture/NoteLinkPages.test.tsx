// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the pages read from a note's links (LUM-1102). Every state shown is the server's.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { CaptureLinkSummary } from "../../../src/api/captures";
import { LINK_MARK, LINK_READING, REASON_SENTENCES } from "../../../src/features/capture/noteLinkWords";
import { NoteLinkPages } from "../../../src/features/capture/NoteLinkPages";

const readNoteLink = vi.fn();

vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: {} }) }));
vi.mock("../../../src/api/captures", async (orig) => ({
  ...(await orig<typeof import("../../../src/api/captures")>()),
  readNoteLink: (...a: unknown[]) => readNoteLink(...a),
}));

const base: CaptureLinkSummary = { id: "l1", url: "https://example.org/a", state: "waiting", can_retry: false };

function show(links: CaptureLinkSummary[], qc = new QueryClient()) {
  const spy = vi.spyOn(qc, "invalidateQueries");
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <NoteLinkPages captureId="cap1" links={links} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return spy;
}

beforeEach(() => {
  readNoteLink.mockReset();
});

describe("NoteLinkPages", () => {
  it("N1 shows the page title and 'site · date' for a read page", () => {
    show([
      { ...base, state: "read", page_title: "Heat pumps explained", page_site: "Home Energy Journal", page_published: "2025-03-04" },
    ]);
    expect(screen.getByText("Heat pumps explained")).toBeTruthy();
    expect(screen.getByText(/Home Energy Journal · 4 Mar 2025/)).toBeTruthy();
    expect(screen.queryByText(LINK_MARK)).toBeNull();
  });

  it("N2 omits the date when the page has none", () => {
    show([{ ...base, state: "read", page_title: "T", page_site: "Site" }]);
    expect(screen.getByText("Site")).toBeTruthy();
  });

  it("N3 says 'Reading the page…' while a row waits", () => {
    show([base]);
    expect(screen.getByText(LINK_READING)).toBeTruthy();
  });

  it("N4 shows the quiet mark and a 'Why?' toggle that names the reason", () => {
    show([{ ...base, state: "not_read", reason: "login_wall" }]);
    expect(screen.getByText(LINK_MARK)).toBeTruthy();
    expect(screen.queryByTestId("note-link-why")).toBeNull();
    const why = screen.getByRole("button", { name: "Why?" });
    expect(why.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(why);
    expect(why.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByTestId("note-link-why").textContent).toContain(REASON_SENTENCES.login_wall);
  });

  it("N5 offers 'Read the page' only when the server says can_retry, on that row", () => {
    show([
      { ...base, id: "a", state: "not_read", reason: "login_wall", can_retry: false },
      { ...base, id: "b", url: "https://example.org/b", state: "not_read", reason: "unreachable", can_retry: true },
    ]);
    expect(screen.getAllByRole("button", { name: "Read the page" })).toHaveLength(1);
  });

  it("N6 the privacy reason links to Settings → Privacy", () => {
    show([{ ...base, state: "not_read", reason: "privacy_level", can_retry: false }]);
    fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    const link = screen.getByRole("link", { name: "Privacy settings" });
    expect(link.getAttribute("href")).toBe("/settings/privacy");
  });

  it("N7 'Read the page' posts that link's id and refetches the detail", async () => {
    readNoteLink.mockResolvedValue({ status: "queued" });
    const spy = show([{ ...base, id: "link-9", state: "not_read", reason: "unreachable", can_retry: true }]);
    fireEvent.click(screen.getByRole("button", { name: "Read the page" }));
    await waitFor(() => expect(readNoteLink).toHaveBeenCalledWith({}, "cap1", "link-9"));
    await waitFor(() => expect(spy).toHaveBeenCalled());
  });

  it("N7b says so when the server declines instead of queueing", async () => {
    readNoteLink.mockResolvedValue({ status: "nothing_to_read" });
    show([{ ...base, state: "not_read", reason: "unreachable", can_retry: true }]);
    fireEvent.click(screen.getByRole("button", { name: "Read the page" }));
    expect((await screen.findByTestId("note-link-answer")).textContent).toContain("nothing to read again");
  });

  it("N8 renders nothing for a note without links", () => {
    const { container } = render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <NoteLinkPages captureId="cap1" links={[]} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(container.textContent).toBe("");
  });

  it("N9 every reason has one plain sentence", () => {
    for (const [reason, sentence] of Object.entries(REASON_SENTENCES)) {
      expect(sentence.length, reason).toBeGreaterThan(10);
      expect(sentence.endsWith(".") || sentence.endsWith("?"), reason).toBe(true);
    }
  });
});
