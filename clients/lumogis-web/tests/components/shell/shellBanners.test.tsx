// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const download = { value: null as unknown };
vi.mock("../../../src/features/setup/useModelDownload", () => ({
  useModelDownload: () => download.value,
}));
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", email: "a@b.c", role: "user" } }),
}));
vi.mock("../../../src/pwa/useOnlineStatus", () => ({ useOnlineStatus: () => true }));
vi.mock("../../../src/components/SecureAddressNotice", () => ({ SecureAddressNotice: () => null }));

vi.mock("../../../src/components/shell/SmallModelNotice", () => ({ SmallModelNotice: () => null }));
vi.mock("../../../src/components/shell/SpeakerRequestLine", () => ({ SpeakerRequestLine: () => null }));

import { ShellBanners } from "../../../src/components/shell/ShellBanners";

describe("ShellBanners (LUM-1009)", () => {
  it("shows the model download to a member while it runs", () => {
    download.value = {
      state: "downloading",
      seconds_left: 45,
      reason: null,
      items: [{ role: "chat", state: "downloading", bytes_done: 1, bytes_total: 4 }],
    };
    render(<ShellBanners />);
    expect(screen.getByText("Lumogis is downloading its AI models")).toBeInTheDocument();
    expect(screen.getByText("Chat will be ready in about a minute.")).toBeInTheDocument();
  });

  it("shows nothing once it is ready", () => {
    download.value = { state: "ready", seconds_left: null, reason: null, items: [] };
    const { container } = render(<ShellBanners />);
    expect(screen.queryByText(/downloading its AI models/)).toBeNull();
    expect(container.querySelector("[data-testid^='model-download']")).toBeNull();
  });

  it("does not show a failed download to a member", () => {
    download.value = { state: "failed", seconds_left: null, reason: "other", items: [] };
    render(<ShellBanners />);
    expect(screen.queryByText("The AI model could not be downloaded")).toBeNull();
  });
});
