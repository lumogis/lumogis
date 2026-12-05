// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelDownload } from "../../../src/api/setup";
import { docUrl } from "../../../src/copy/docLinks";

const auth = { role: "admin" as "admin" | "user" };
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", email: "a@b.c", role: auth.role } }),
}));
const poll = { value: null as ModelDownload | null };
vi.mock("../../../src/features/setup/useModelDownload", () => ({
  useModelDownload: () => poll.value,
}));

import { ModelDownloadStatus } from "../../../src/features/setup/ModelDownloadStatus";

const downloading = (percentKnown: boolean): ModelDownload => ({
  state: "downloading",
  seconds_left: 410,
  reason: null,
  items: [
    { role: "search", state: "ready", bytes_done: 10, bytes_total: 10 },
    {
      role: "chat",
      state: "downloading",
      bytes_done: 5,
      bytes_total: percentKnown ? 20 : null,
    },
  ],
});

describe("ModelDownloadStatus", () => {
  it("card: a <progress> with a value when the percent is known", () => {
    render(<ModelDownloadStatus variant="card" models={downloading(true)} />);
    const bar = screen.getByRole("progressbar", { name: "Model download" });
    expect(bar).toHaveAttribute("value", "50");
  });

  it("card: an indeterminate <progress> (no value) when the percent is unknown", () => {
    render(<ModelDownloadStatus variant="card" models={downloading(false)} />);
    const bar = screen.getByRole("progressbar", { name: "Model download" });
    expect(bar).not.toHaveAttribute("value");
  });

  it("puts aria-live on the text, not on the bar", () => {
    render(<ModelDownloadStatus variant="card" models={downloading(true)} />);
    const bar = screen.getByRole("progressbar");
    expect(bar.closest("[aria-live]")).toBeNull();
    expect(screen.getByText("Lumogis is downloading its AI models").closest("[aria-live]")).toHaveAttribute(
      "aria-live",
      "polite",
    );
  });

  it.each<[string, ModelDownload]>([
    ["ready", { state: "ready", items: [], seconds_left: null, reason: null }],
    ["checking", { state: "checking", items: [], seconds_left: null, reason: null }],
  ])("banner is hidden while %s", (_n, m) => {
    const { container } = render(<ModelDownloadStatus variant="banner" models={m} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("banner is hidden when there is no block", () => {
    const { container } = render(<ModelDownloadStatus variant="banner" models={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  const failed: ModelDownload = { state: "failed", items: [], seconds_left: null, reason: "other" };

  it("failed: admins see it with the troubleshooting link in a new tab", () => {
    auth.role = "admin";
    render(<ModelDownloadStatus variant="banner" models={failed} />);
    const link = screen.getByRole("link", { name: /What to check/ });
    expect(link).toHaveAttribute(
      "href",
      docUrl("docs/guides/troubleshooting.md", "the-first-download-seems-stuck"),
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it("failed: a member sees nothing in the banner", () => {
    auth.role = "user";
    const { container } = render(<ModelDownloadStatus variant="banner" models={failed} />);
    expect(container).toBeEmptyDOMElement();
    auth.role = "admin";
  });

  it("line variant renders one status line", () => {
    render(<ModelDownloadStatus variant="line" models={downloading(true)} />);
    expect(screen.getByTestId("model-download-line")).toHaveTextContent(
      "Chat will be ready in about 7 minutes.",
    );
  });

  it("Done step announcement: 'Chat is ready.' only when announceReady", () => {
    const ready: ModelDownload = {
      state: "ready",
      seconds_left: null,
      reason: null,
      items: [
        { role: "search", state: "ready", bytes_done: null, bytes_total: null },
        { role: "chat", state: "ready", bytes_done: null, bytes_total: null },
      ],
    };
    const { container, rerender } = render(<ModelDownloadStatus variant="line" models={ready} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<ModelDownloadStatus variant="line" models={ready} announceReady />);
    expect(screen.getByText("Chat is ready.")).toBeInTheDocument();
  });

  it("polls through the hook when no block is passed", () => {
    poll.value = downloading(true);
    render(<ModelDownloadStatus variant="banner" />);
    expect(screen.getByText("Lumogis is downloading its AI models")).toBeInTheDocument();
    poll.value = null;
  });
});
