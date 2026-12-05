// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — Settings → Look and feel (LUM-1013): the per-device "Show the model's
// thinking" switch. W17.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { help } from "../../../src/copy/help";
import { getFollowUpsShown } from "../../../src/design/followUpsShown";
import { getThinkingShown } from "../../../src/design/thinkingShown";
import { MeAppearanceView } from "../../../src/features/me/MeAppearanceView";

beforeEach(() => localStorage.clear());

describe("MeAppearanceView — Chat section (W17)", () => {
  it("has a Chat section with a switch named by its row text, on by default", () => {
    render(<MeAppearanceView />);
    expect(screen.getByRole("heading", { level: 2, name: "Chat" })).toBeInTheDocument();
    expect(screen.getByText("Choices for chats on this device.")).toBeInTheDocument();
    const sw = screen.getByRole("switch", { name: "Show the model's thinking" });
    expect(sw).toBeChecked();
    // The row text is the same words the switch is named by.
    expect(screen.getAllByText("Show the model's thinking").length).toBeGreaterThanOrEqual(1);
  });

  it("toggling updates thinkingShown and stores the choice per device", async () => {
    const user = userEvent.setup();
    render(<MeAppearanceView />);
    const sw = screen.getByRole("switch", { name: "Show the model's thinking" });
    await user.click(sw);
    expect(sw).not.toBeChecked();
    expect(getThinkingShown()).toBe(false);
    expect(localStorage.getItem("lumogis-thinking-hidden")).toBe("1");
    await user.click(sw);
    expect(sw).toBeChecked();
    expect(getThinkingShown()).toBe(true);
    expect(localStorage.getItem("lumogis-thinking-hidden")).toBeNull();
  });

  it("explains what turning it off does, in the shared help copy", async () => {
    const user = userEvent.setup();
    render(<MeAppearanceView />);
    await user.click(screen.getByRole("button", { name: /the model's thinking/i }));
    expect(await screen.findByText(help.thinking.about)).toBeInTheDocument();
  });

  it("has a follow-up suggestions switch, on by default, stored per device (LUM-1041)", async () => {
    const user = userEvent.setup();
    render(<MeAppearanceView />);
    const sw = screen.getByRole("switch", { name: "Suggest follow-up questions" });
    expect(sw).toBeChecked();
    await user.click(sw);
    expect(sw).not.toBeChecked();
    expect(getFollowUpsShown()).toBe(false);
    expect(localStorage.getItem("lumogis-followups-hidden")).toBe("1");
    await user.click(sw);
    expect(localStorage.getItem("lumogis-followups-hidden")).toBeNull();
    // The thinking switch is a separate choice.
    expect(getThinkingShown()).toBe(true);
  });

  it("explains the follow-up request in the shared help copy", async () => {
    const user = userEvent.setup();
    render(<MeAppearanceView />);
    await user.click(screen.getByRole("button", { name: /follow-up suggestions/i }));
    expect(await screen.findByText(help.followUps.about)).toBeInTheDocument();
  });

  it("keeps the colour theme section", () => {
    render(<MeAppearanceView />);
    expect(screen.getByRole("heading", { level: 2, name: "Colour theme" })).toBeInTheDocument();
  });
});
