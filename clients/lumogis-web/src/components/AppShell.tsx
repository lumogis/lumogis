// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// AppShell (LUM-993 Pass 2a): no header bar. Wide screens get the sidebar
// (AppSidebar), phones the tab bar (MobileNav); the switch is a container query
// at 720 px on `.lumogis-shell` (tokens.css). The legacy `lumogis-shell__*`
// classes sit on wrappers and only decide which of the two shows: a Tailwind
// display class on the nav itself would beat their `display: none`.

import type { ReactNode } from "react";

import { useLocation } from "react-router-dom";

import { hasUpdate, type UpdateStatusResponse } from "../api/adminUpdateStatus";
import { KeyboardProxy } from "../features/capture/plusFocus";
import { useVisualViewportHeight } from "../hooks/useVisualViewportHeight";
import { IosInstallSheet } from "./IosInstallSheet";
import { AppSidebar } from "./shell/AppSidebar";
import { MobileNav } from "./shell/MobileNav";
import { SidebarSlotProvider } from "./shell/SidebarSlot";
import { ShellBanners } from "./shell/ShellBanners";
import { isNoteEditorPath, type NavKey, type ShellNavLists } from "./shell/navItems";
import type { PageWidth } from "./shell/pageWidth";
import { TooltipProvider } from "./ui/tooltip";

export type ShellNav = ShellNavLists;

export interface AppShellProps {
  children: ReactNode;
  nav: ShellNav;
  activeKey: NavKey;
  onNavigate: (href: string) => void;
  /** LUM-1048: the account row shows this label; the email while it is null/undefined. */
  accountLabel?: string | null;
  /** LUM-1072: the page column the current page sits in (`pathToPageWidth`); defaults to "column". */
  pageWidth?: PageWidth;
  /** LUM-1080: an admin's update status (undefined for members, while loading and on error). */
  updateStatus?: UpdateStatusResponse;
}

export function AppShell({ children, nav, activeKey, onNavigate, accountLabel, pageWidth = "column", updateStatus }: AppShellProps): JSX.Element {
  // LUM-1047: on a phone the shell follows the visible viewport (keyboard, pan).
  useVisualViewportHeight();
  // LUM-977: a note fills the phone screen, so the tab bar is not rendered on the editor routes.
  const { pathname } = useLocation();
  const hideTabBar = isNoteEditorPath(pathname);
  return (
    <TooltipProvider>
      {/* LUM-1048: a page (/chat) may put content into the sidebar's slot. */}
      <SidebarSlotProvider>
      <div className="lumogis-shell" data-testid="lumogis-shell">
        <div className="lumogis-shell__body">
          <div className="lumogis-shell__sidebar">
            <AppSidebar
              className="h-full"
              primary={nav.primary}
              secondary={nav.secondary}
              activeKey={activeKey}
              onNavigate={onNavigate}
              pendingApprovals={nav.pendingApprovals}
              accountLabel={accountLabel}
              updateStatus={updateStatus}
            />
          </div>
          <main className="lumogis-shell__main" id="lumogis-main">
            {pageWidth === "full" ? (
              /* A notice takes its height from the page, so the foot of a full page stays on screen.
                 Where too little would be left (a small phone, the keyboard open), `main` scrolls instead. */
              <div className="flex h-full flex-col" data-testid="page-full">
                <div className="shrink-0">
                  <ShellBanners onNavigate={onNavigate} />
                </div>
                <div className="min-h-[min(100%,24rem)] flex-1">{children}</div>
              </div>
            ) : (
              <div className="lumogis-shell__page" data-page-width={pageWidth} data-testid="page-column">
                <ShellBanners onNavigate={onNavigate} />
                {children}
              </div>
            )}
          </main>
        </div>
        {hideTabBar ? null : (
          <div className="lumogis-shell__bottom">
            <MobileNav
              className="w-full"
              tabs={nav.tabs}
              more={nav.more}
              activeKey={activeKey}
              onNavigate={onNavigate}
              pendingApprovals={nav.pendingApprovals}
              updateAvailable={hasUpdate(updateStatus)}
            />
          </div>
        )}
        {/* LUM-977 P11: the + button's keyboard proxy sits above the routes so the navigation keeps it. */}
        <KeyboardProxy />
        {/* LUM-988: iPhone "Add to Home Screen" sheet; renders nothing anywhere else. */}
        <IosInstallSheet />
      </div>
      </SidebarSlotProvider>
    </TooltipProvider>
  );
}
