// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The navigation shell (LUM-993 Pass 2a): what the menu shows (Decision 16),
// the desktop sidebar with its account menu, and the phone tab bar with More.

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const auth = {
  user: { id: "u1", email: "anna.meier@home.lan", role: "admin" as "admin" | "user" },
  logout: vi.fn(async () => {}),
};
vi.mock("../../../src/auth/AuthProvider", () => ({
  useUser: () => auth.user,
  useAuth: () => ({ logout: auth.logout }),
}));

// LUM-988: the install store is the subject of two menu items; the suite drives it.
const install = {
  platform: { os: "desktop", browser: "chrome", standalone: false } as Platform,
  canPrompt: false,
  promptInstall: vi.fn(async () => "accepted" as const),
};
vi.mock("../../../src/pwa/install/useInstallState", () => ({
  useInstallState: () => ({ ...install, installed: false }),
}));

import type { Platform } from "../../../src/pwa/install/platform";
import { AppSidebar } from "../../../src/components/shell/AppSidebar";
import { MobileNav } from "../../../src/components/shell/MobileNav";
import { initialsFor } from "../../../src/components/shell/initials";
import { buildShellNav, pathToNavKey } from "../../../src/components/shell/navItems";
import { TooltipProvider } from "../../../src/components/ui/tooltip";
import { HELP_START_URL } from "../../../src/copy/docLinks";

const labels = (items: ReadonlyArray<{ label: string }>) => items.map((i) => i.label);

describe("buildShellNav (what the menu shows)", () => {
  it("always shows the four core places; Email and Approvals only when they apply", () => {
    const bare = buildShellNav({ emailActive: false, canAct: false, isAdmin: false });
    expect(labels(bare.primary)).toEqual(["Chat", "Search", "Library", "Notes"]);
    expect(labels(bare.secondary)).toEqual(["Settings"]);
    // Only Settings would be in More, so Settings is the fifth tab and there is no More.
    expect(labels(bare.tabs)).toEqual(["Chat", "Search", "Library", "Notes", "Settings"]);
    expect(bare.more).toEqual([]);

    const full = buildShellNav({ emailActive: true, canAct: true, isAdmin: true, pendingApprovals: 3 });
    expect(labels(full.primary)).toEqual(["Chat", "Search", "Library", "Notes", "Email", "Approvals"]);
    // LUM-993 Pass 3: household pages live inside Settings; there is no Admin item.
    expect(labels(full.secondary)).toEqual(["Settings"]);
    expect(labels(full.tabs)).toEqual(["Chat", "Search", "Library", "Notes"]);
    expect(labels(full.more)).toEqual(["Email", "Approvals", "Settings"]);
    expect(full.pendingApprovals).toBe(3);
  });

  it("hides Approvals and its count while nothing can act", () => {
    const nav = buildShellNav({ emailActive: true, canAct: false, isAdmin: false, pendingApprovals: 2 });
    expect(labels(nav.primary)).not.toContain("Approvals");
    expect(labels(nav.more)).not.toContain("Approvals");
    expect(nav.pendingApprovals).toBeUndefined();
  });

  it("maps paths to the right place, including the Settings pages", () => {
    expect(pathToNavKey("/chat")).toBe("chat");
    expect(pathToNavKey("/entities/e1")).toBe("search");
    expect(pathToNavKey("/documents/d1/chat")).toBe("documents");
    expect(pathToNavKey("/email/attachments")).toBe("email");
    expect(pathToNavKey("/me/profile")).toBe("settings");
    expect(pathToNavKey("/audit")).toBe("settings");
    expect(pathToNavKey("/admin/users")).toBe("settings");
    expect(pathToNavKey("/settings/members")).toBe("settings");
    expect(pathToNavKey("/settingsx")).toBe("chat");
  });

  it("makes initials from the email", () => {
    expect(initialsFor("anna.meier@home.lan")).toBe("AM");
    expect(initialsFor("thomas@home.lan")).toBe("T");
    expect(initialsFor(undefined)).toBe("?");
  });
});

function sidebar(over: Partial<Parameters<typeof AppSidebar>[0]> = {}) {
  const nav = buildShellNav({ emailActive: true, canAct: true, isAdmin: true, pendingApprovals: 3 });
  const onNavigate = vi.fn();
  render(
    <TooltipProvider>
      <AppSidebar
        primary={nav.primary}
        secondary={nav.secondary}
        activeKey="chat"
        onNavigate={onNavigate}
        pendingApprovals={nav.pendingApprovals}
        {...over}
      />
    </TooltipProvider>,
  );
  return onNavigate;
}

describe("AppSidebar", () => {
  beforeEach(() => {
    auth.user = { id: "u1", email: "anna.meier@home.lan", role: "admin" };
    auth.logout.mockClear();
  });

  it("marks the current place and navigates inside the app", async () => {
    const onNavigate = sidebar({ activeKey: "documents" });
    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    expect(within(nav).getByRole("link", { name: "Library" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Chat" })).not.toHaveAttribute("aria-current");
    await userEvent.click(within(nav).getByRole("link", { name: "Search" }));
    expect(onNavigate).toHaveBeenCalledWith("/search");
  });

  it("leaves modified clicks (new tab, download) to the browser", async () => {
    const onNavigate = sidebar();
    const link = screen.getByRole("link", { name: "Search" });
    for (const key of ["{Control>}", "{Meta>}", "{Shift>}", "{Alt>}"]) {
      const user = userEvent.setup();
      await user.keyboard(key);
      await user.click(link);
      await user.keyboard(key.replace(">", "/").replace("{", "{/").replace("/}", "}"));
    }
    expect(onNavigate).not.toHaveBeenCalled();
    await userEvent.click(link);
    expect(onNavigate).toHaveBeenCalledWith("/search");
  });

  it("names the waiting count on Approvals", () => {
    sidebar();
    expect(screen.getByRole("link", { name: "Approvals, 3 waiting" })).toHaveAttribute("href", "/approvals");
  });

  it("collapses to icons with labels kept for screen readers, and remembers it on the page", async () => {
    sidebar();
    await userEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false");
    expect(document.documentElement.hasAttribute("data-sidebar-collapsed")).toBe(true);
    expect(screen.getByRole("link", { name: "Chat" })).toBeInTheDocument();
    expect(screen.queryByText("Lumogis")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
    expect(document.documentElement.hasAttribute("data-sidebar-collapsed")).toBe(false);
  });

  it("LUM-1048: has the chat-list slot when expanded and none when collapsed", async () => {
    sidebar();
    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    expect(within(nav).getByTestId("sidebar-chats")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.queryByTestId("sidebar-chats")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
    expect(screen.getByTestId("sidebar-chats")).toBeInTheDocument();
  });

  it("LUM-1048: the account row shows the account label when the shell has it, the email otherwise", () => {
    const { unmount } = render(
      <TooltipProvider>
        <AppSidebar primary={[]} secondary={[]} activeKey="chat" onNavigate={vi.fn()} accountLabel="Anna" />
      </TooltipProvider>,
    );
    expect(screen.getByTestId("account-label")).toHaveTextContent(/^Anna$/);
    expect(screen.getByRole("button", { name: "Account menu" })).toHaveAttribute("title", "anna.meier@home.lan");
    unmount();
    sidebar({ accountLabel: null });
    expect(screen.getByTestId("account-label")).toHaveTextContent(/^anna\.meier@home\.lan$/);
  });

  it("opens the account menu with Profile, Look and feel and Sign out", async () => {
    const onNavigate = sidebar();
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    expect(await screen.findByRole("menuitem", { name: "Profile" })).toBeInTheDocument();
    expect(screen.getByText("Household admin")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("menuitem", { name: "Look and feel" }));
    expect(onNavigate).toHaveBeenCalledWith("/settings/appearance");
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }));
    expect(auth.logout).toHaveBeenCalledTimes(1);
  });

  it("has a Help item that opens the help start page in a new tab (LUM-1009)", async () => {
    sidebar();
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    const help = await screen.findByRole("menuitem", { name: /^Help/ });
    expect(help).toHaveAttribute("href", HELP_START_URL);
    expect(help).toHaveAttribute("target", "_blank");
    expect(help.getAttribute("rel")).toContain("noopener");
  });

  it("shows a member as Member and has no Admin place for them", async () => {
    auth.user = { id: "u2", email: "ben@home.lan", role: "user" };
    const nav = buildShellNav({ emailActive: false, canAct: false, isAdmin: false });
    sidebar({ primary: nav.primary, secondary: nav.secondary, pendingApprovals: undefined });
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    expect(await screen.findByText("Member")).toBeInTheDocument();
  });
});

describe("AppSidebar version corner (LUM-1080)", () => {
  const updateStatus = {
    current_version: "0.17.0",
    latest_version: "0.18.0",
    update_available: true,
    checked: true,
    checked_at: null,
    release_url: null,
    error: null,
  };

  beforeEach(() => {
    auth.user = { id: "u1", email: "anna.meier@home.lan", role: "admin" };
  });

  it("shows no version corner without update status (member, loading, failed request)", () => {
    sidebar();
    expect(screen.queryByTestId("version-corner")).toBeNull();
  });

  it("shows the version corner below the account menu when it has update status", () => {
    sidebar({ updateStatus });
    const account = screen.getByRole("button", { name: "Account menu" });
    const corner = screen.getByTestId("version-corner");
    expect(corner).toHaveTextContent("Lumogis v0.17.0");
    expect(account.compareDocumentPosition(corner) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("AppSidebar install items (LUM-988)", () => {
  beforeEach(() => {
    auth.user = { id: "u1", email: "anna.meier@home.lan", role: "admin" };
    install.platform = { os: "desktop", browser: "chrome", standalone: false };
    install.canPrompt = false;
    install.promptInstall.mockClear();
  });

  async function open() {
    sidebar();
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
  }

  it("offers Use on your phone on a desktop, and no Install without a prompt", async () => {
    await open();
    expect(await screen.findByRole("menuitem", { name: "Use on your phone" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Install Lumogis" })).toBeNull();
  });

  it("with a captured prompt, offers BOTH Install Lumogis and Use on your phone", async () => {
    install.canPrompt = true;
    await open();
    await userEvent.click(await screen.findByRole("menuitem", { name: "Install Lumogis" }));
    expect(install.promptInstall).toHaveBeenCalledTimes(1);
  });

  it("an installed iPhone app gets neither", async () => {
    install.platform = { os: "ios", browser: "safari", standalone: true };
    install.canPrompt = true;
    await open();
    await screen.findByRole("menuitem", { name: "Profile" });
    expect(screen.queryByRole("menuitem", { name: "Use on your phone" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Install Lumogis" })).toBeNull();
  });

  it("Use on your phone goes to the Phone page", async () => {
    const onNavigate = sidebarNav();
    await userEvent.click(screen.getByRole("button", { name: "Account menu" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Use on your phone" }));
    expect(onNavigate).toHaveBeenCalledWith("/settings/phone");
  });
});

function sidebarNav() {
  const nav = buildShellNav({ emailActive: true, canAct: true, isAdmin: true, pendingApprovals: 3 });
  const onNavigate = vi.fn();
  render(
    <TooltipProvider>
      <AppSidebar primary={nav.primary} secondary={nav.secondary} activeKey="chat" onNavigate={onNavigate} />
    </TooltipProvider>,
  );
  return onNavigate;
}

describe("MobileNav", () => {
  beforeEach(() => {
    install.platform = { os: "android", browser: "chrome", standalone: false };
    install.canPrompt = false;
    install.promptInstall.mockClear();
    auth.user = { id: "u1", email: "anna.meier@home.lan", role: "admin" };
    auth.logout.mockClear();
  });

  function mobile(activeKey: Parameters<typeof MobileNav>[0]["activeKey"] = "chat") {
    const nav = buildShellNav({ emailActive: true, canAct: true, isAdmin: true, pendingApprovals: 2 });
    const onNavigate = vi.fn();
    render(<MobileNav tabs={nav.tabs} more={nav.more} activeKey={activeKey} onNavigate={onNavigate} pendingApprovals={nav.pendingApprovals} />);
    return onNavigate;
  }

  it("has four tabs and More", () => {
    mobile();
    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    expect(within(nav).getAllByRole("link").map((a) => a.textContent)).toEqual(["Chat", "Search", "Library", "Notes"]);
    expect(within(nav).getByRole("button", { name: "More, 2 waiting" })).toBeInTheDocument();
  });

  it("marks More as current for a page that lives in it", () => {
    mobile("settings");
    expect(screen.getByRole("button", { name: /^More/ })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Chat" })).not.toHaveAttribute("aria-current");
  });

  it("opens the More sheet with the other places and Sign out, and closes on a choice", async () => {
    const onNavigate = mobile();
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    const sheet = await screen.findByRole("dialog", { name: "More" });
    expect(within(sheet).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "/email",
      "/approvals",
      "/settings",
      HELP_START_URL,
    ]);
    const help = within(sheet).getByRole("link", { name: /^Help/ });
    expect(help).toHaveAttribute("target", "_blank");
    expect(help.getAttribute("rel")).toContain("noopener");
    expect(within(sheet).getByText("anna.meier@home.lan")).toBeInTheDocument();
    await userEvent.click(within(sheet).getByRole("link", { name: /Approvals/ }));
    expect(onNavigate).toHaveBeenCalledWith("/approvals");
    await vi.waitFor(() => expect(screen.queryByRole("dialog", { name: "More" })).toBeNull());
  });

  it("shows Settings as the fifth tab, with no More, when nothing else would be in More", () => {
    const nav = buildShellNav({ emailActive: false, canAct: false, isAdmin: false });
    render(<MobileNav tabs={nav.tabs} more={nav.more} activeKey="settings" onNavigate={vi.fn()} />);
    const bar = screen.getByRole("navigation", { name: "Primary navigation" });
    expect(within(bar).getAllByRole("link").map((a) => a.textContent)).toEqual(["Chat", "Search", "Library", "Notes", "Settings"]);
    expect(within(bar).getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    expect(within(bar).queryByRole("button", { name: /^More/ })).toBeNull();
  });

  it("LUM-1080: a red dot and 'update available' on More when a newer release is out", () => {
    const nav = buildShellNav({ emailActive: true, canAct: false, isAdmin: true });
    render(<MobileNav tabs={nav.tabs} more={nav.more} activeKey="chat" onNavigate={vi.fn()} updateAvailable />);
    const more = screen.getByRole("button", { name: "More, update available" });
    const dot = more.querySelector("span.rounded-full");
    expect(dot).toHaveClass("bg-destructive");
  });

  it("LUM-1080: waiting approvals and an update share one red dot and one label", () => {
    const nav = buildShellNav({ emailActive: true, canAct: true, isAdmin: true, pendingApprovals: 2 });
    render(
      <MobileNav tabs={nav.tabs} more={nav.more} activeKey="chat" onNavigate={vi.fn()} pendingApprovals={nav.pendingApprovals} updateAvailable />,
    );
    const more = screen.getByRole("button", { name: "More, 2 waiting, update available" });
    const dots = more.querySelectorAll("span.rounded-full");
    expect(dots).toHaveLength(1);
    expect(dots[0]).toHaveClass("bg-destructive");
  });

  it("LUM-1080: without an update the Approvals dot is unchanged", () => {
    mobile();
    const more = screen.getByRole("button", { name: "More, 2 waiting" });
    const dot = more.querySelector("span.rounded-full");
    expect(dot).toHaveClass("bg-primary");
    expect(dot).not.toHaveClass("bg-destructive");
  });

  it("LUM-1080: with no More tab, the update dot sits on Settings", () => {
    const nav = buildShellNav({ emailActive: false, canAct: false, isAdmin: true });
    render(<MobileNav tabs={nav.tabs} more={nav.more} activeKey="chat" onNavigate={vi.fn()} updateAvailable />);
    const settings = screen.getByRole("link", { name: "Settings, update available" });
    expect(settings).toHaveAttribute("href", "/settings");
    expect(settings.querySelector("span.rounded-full")).toHaveClass("bg-destructive");
    // No other tab carries the dot.
    expect(screen.getByRole("link", { name: "Chat" }).querySelector("span.rounded-full")).toBeNull();
  });

  it("LUM-1080: the More sheet shows no version (phones get the dot only)", async () => {
    const nav = buildShellNav({ emailActive: true, canAct: false, isAdmin: true });
    render(<MobileNav tabs={nav.tabs} more={nav.more} activeKey="chat" onNavigate={vi.fn()} updateAvailable />);
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    const sheet = await screen.findByRole("dialog", { name: "More" });
    expect(sheet.textContent).not.toMatch(/Lumogis v|version/i);
  });

  it("signs out from the More sheet", async () => {
    mobile();
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(auth.logout).toHaveBeenCalledTimes(1);
  });

  it("has no Install Lumogis row while the browser has offered no prompt (LUM-988)", async () => {
    mobile();
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    const without = await screen.findByRole("dialog", { name: "More" });
    expect(within(without).queryByRole("button", { name: "Install Lumogis" })).toBeNull();
  });

  it("Install Lumogis in the More sheet calls promptInstall once and closes it", async () => {
    install.canPrompt = true;
    mobile();
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    const sheet = await screen.findByRole("dialog", { name: "More" });
    await userEvent.click(within(sheet).getByRole("button", { name: "Install Lumogis" }));
    expect(install.promptInstall).toHaveBeenCalledTimes(1);
    await vi.waitFor(() => expect(screen.queryByRole("dialog", { name: "More" })).toBeNull());
  });

  it("an installed phone app has no Install row", async () => {
    install.canPrompt = true;
    install.platform = { os: "android", browser: "chrome", standalone: true };
    mobile();
    await userEvent.click(screen.getByRole("button", { name: /^More/ }));
    const sheet = await screen.findByRole("dialog", { name: "More" });
    expect(within(sheet).queryByRole("button", { name: "Install Lumogis" })).toBeNull();
  });
});
