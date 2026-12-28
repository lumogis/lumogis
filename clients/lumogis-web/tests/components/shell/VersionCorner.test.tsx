// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1080: the admin's version corner at the foot of the sidebar. Props only:
// the line (or, collapsed, the info icon), the red mark, and the popover's three
// states (update out / latest / not checked).

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { UpdateStatusResponse } from "../../../src/api/adminUpdateStatus";
import { VersionCorner } from "../../../src/components/shell/VersionCorner";
import { TooltipProvider } from "../../../src/components/ui/tooltip";

const RELEASE = "https://github.com/lumogis/lumogis/releases/tag/v0.18.0";

function status(over: Partial<UpdateStatusResponse> = {}): UpdateStatusResponse {
  return {
    current_version: "0.17.0",
    latest_version: "v0.18.0",
    update_available: true,
    checked: true,
    checked_at: "2026-12-10T08:00:00Z",
    release_url: RELEASE,
    error: null,
    ...over,
  };
}

function corner(s: UpdateStatusResponse, collapsed = false) {
  const onNavigate = vi.fn();
  render(
    <TooltipProvider>
      <VersionCorner status={s} collapsed={collapsed} onNavigate={onNavigate} />
    </TooltipProvider>,
  );
  return { onNavigate, trigger: screen.getByTestId("version-corner") };
}

async function openPopover(trigger: HTMLElement) {
  await userEvent.click(trigger);
  return screen.findByRole("dialog");
}

afterEach(() => {
  localStorage.clear();
});

describe("VersionCorner (expanded)", () => {
  it("shows the version with a red mark and opens a popover naming the new release", async () => {
    const { onNavigate, trigger } = corner(status());
    expect(trigger).toHaveTextContent("Lumogis v0.17.0");
    expect(trigger).toHaveAccessibleName("Lumogis v0.17.0, update available");
    expect(screen.getByTestId("version-corner-alert")).toBeInTheDocument();

    const pop = await openPopover(trigger);
    expect(within(pop).getByText("Lumogis 0.18.0 is out")).toBeInTheDocument();
    expect(within(pop).getByText("You are running 0.17.0.")).toBeInTheDocument();
    const whatsNew = within(pop).getByRole("link", { name: /What's new/ });
    expect(whatsNew).toHaveAttribute("href", RELEASE);
    expect(whatsNew).toHaveAttribute("target", "_blank");
    expect(whatsNew.getAttribute("rel")).toContain("noopener");

    const how = within(pop).getByRole("link", { name: "How to update" });
    expect(how).toHaveAttribute("href", "/settings/health");
    await userEvent.click(how);
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(onNavigate).toHaveBeenCalledWith("/settings/health");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("leaves a modified click on How to update to the browser", async () => {
    const { onNavigate, trigger } = corner(status());
    const pop = await openPopover(trigger);
    const user = userEvent.setup();
    await user.keyboard("{Control>}");
    await user.click(within(pop).getByRole("link", { name: "How to update" }));
    await user.keyboard("{/Control}");
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it.each([null, "javascript:alert(1)"])("hides What's new for release URL %s", async (release_url) => {
    const { trigger } = corner(status({ release_url }));
    const pop = await openPopover(trigger);
    expect(within(pop).queryByRole("link", { name: /What's new/ })).toBeNull();
    expect(within(pop).getByRole("link", { name: "How to update" })).toBeInTheDocument();
  });

  it("says a newer Lumogis is out when the server names no version", async () => {
    const { trigger } = corner(status({ latest_version: null }));
    const pop = await openPopover(trigger);
    expect(within(pop).getByText("A newer Lumogis is out")).toBeInTheDocument();
  });

  it("with no update: no mark, and the popover says this is the latest version", async () => {
    const { trigger } = corner(status({ update_available: false, latest_version: "0.17.0" }));
    expect(screen.queryByTestId("version-corner-alert")).toBeNull();
    expect(trigger).toHaveAccessibleName("Lumogis v0.17.0");
    const pop = await openPopover(trigger);
    expect(within(pop).getByText("Lumogis 0.17.0")).toBeInTheDocument();
    expect(within(pop).getByText("This is the latest version.")).toBeInTheDocument();
    expect(within(pop).queryByRole("link")).toBeNull();
  });

  it("with the check off or failed: version only, no mark, no claim, no error text", async () => {
    const { trigger } = corner(
      status({ checked: false, update_available: true, latest_version: null, release_url: null, error: "GitHub said 403" }),
    );
    expect(trigger).toHaveTextContent("Lumogis v0.17.0");
    expect(screen.queryByTestId("version-corner-alert")).toBeNull();
    const pop = await openPopover(trigger);
    expect(within(pop).getByText("Lumogis 0.17.0")).toBeInTheDocument();
    expect(pop.textContent).not.toMatch(/latest/i);
    expect(pop.textContent).not.toContain("GitHub said 403");
    expect(within(pop).queryByRole("link")).toBeNull();
  });

  it("makes no 'latest' claim when the server could not compare versions", async () => {
    const { trigger } = corner(
      status({ update_available: false, latest_version: "nightly", error: "could not compare versions (non-PEP440 tag)" }),
    );
    expect(screen.queryByTestId("version-corner-alert")).toBeNull();
    const pop = await openPopover(trigger);
    expect(within(pop).getByText("Lumogis 0.17.0")).toBeInTheDocument();
    expect(pop.textContent).not.toMatch(/latest/i);
    expect(pop.textContent).not.toContain("could not compare");
  });

  it("keeps the mark after the Health card's Dismiss (Decision 1)", () => {
    localStorage.setItem("lumogis.admin.updateDismissedVersion", "0.18.0");
    corner(status({ latest_version: "0.18.0" }));
    expect(screen.getByTestId("version-corner-alert")).toBeInTheDocument();
  });
});

describe("VersionCorner (collapsed)", () => {
  it("shows an info icon with a red dot and opens the same popover", async () => {
    const { trigger } = corner(status(), true);
    expect(trigger).not.toHaveTextContent("Lumogis v0.17.0");
    expect(trigger).toHaveAccessibleName("Lumogis v0.17.0, update available");
    expect(screen.getByTestId("version-corner-dot")).toBeInTheDocument();
    const pop = await openPopover(trigger);
    expect(within(pop).getByText("Lumogis 0.18.0 is out")).toBeInTheDocument();
  });

  it("has no dot without an update", () => {
    corner(status({ update_available: false }), true);
    expect(screen.queryByTestId("version-corner-dot")).toBeNull();
  });
});
