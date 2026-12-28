// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The phone tab bar (LUM-993 Pass 2a): Chat, Search, Library, Capture and More.
// More opens a sheet from the bottom with everything else (Email and Approvals
// when they apply, Settings, Sign out). The More tab is the
// current tab whenever the page lives in that sheet.
// With nothing but Settings to put there, Settings is the fifth tab and there
// is no More (LUM-993 follow-up).
// LUM-1080: phones show no version. When a newer release is out, an admin sees a
// red dot on More (or on the Settings tab when there is no More).

import { CircleHelp, Download, LogOut, Menu } from "lucide-react";
import { useState, type MouseEvent } from "react";

import { useUser } from "../../auth/AuthProvider";
import { useRequestSignOut } from "../../features/auth/signOutRequest";
import { HELP_START_URL } from "../../copy/docLinks";
import { INSTALL_COPY } from "../../copy/install";
import { useInstallState } from "../../pwa/install/useInstallState";
import { Badge } from "../ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "../ui/sheet";

import type { NavItem, NavKey } from "./navItems";
import { isPlainLeftClick } from "./plainClick";
import { cn } from "@/lib/utils";

export interface MobileNavProps {
  tabs: ReadonlyArray<NavItem>;
  more: ReadonlyArray<NavItem>;
  activeKey: NavKey;
  onNavigate: (href: string) => void;
  pendingApprovals?: number;
  /** LUM-1080: an admin's server has a newer release (`hasUpdate`); shows a red dot. */
  updateAvailable?: boolean;
  className?: string;
}

const DOT_CLASS = "absolute top-2 right-[calc(50%-14px)] size-2 rounded-full";

const tabClass = (active: boolean) =>
  cn(
    "flex min-h-14 min-w-0 flex-1 flex-col items-center justify-center gap-0.5 rounded-md text-xs font-medium no-underline outline-none focus-visible:ring-3 focus-visible:ring-ring",
    active ? "text-accent-text hover:text-accent-text" : "text-muted-foreground hover:text-foreground",
  );

export function MobileNav({
  tabs,
  more,
  activeKey,
  onNavigate,
  pendingApprovals,
  updateAvailable = false,
  className,
}: MobileNavProps): JSX.Element {
  const user = useUser();
  const requestSignOut = useRequestSignOut();
  const { platform, canPrompt, promptInstall } = useInstallState();
  const [open, setOpen] = useState(false);
  const moreActive = more.some((m) => m.key === activeKey);
  const waiting = pendingApprovals !== undefined && pendingApprovals > 0 && more.some((m) => m.key === "approvals");

  const go = (href: string) => (e: MouseEvent<HTMLAnchorElement>) => {
    if (!isPlainLeftClick(e)) return;
    e.preventDefault();
    setOpen(false);
    onNavigate(href);
  };

  return (
    <nav aria-label="Primary navigation" className={cn("flex items-stretch gap-1 px-1", className)}>
      {tabs.map((item) => {
        const Icon = item.icon;
        const active = item.key === activeKey;
        // With no More tab, the update dot sits on Settings (LUM-1080).
        const updateDot = updateAvailable && more.length === 0 && item.key === "settings";
        return (
          <a
            key={item.key}
            href={item.href}
            aria-current={active ? "page" : undefined}
            aria-label={updateDot ? `${item.label}, update available` : undefined}
            onClick={go(item.href)}
            className={cn(tabClass(active), updateDot && "relative")}
          >
            <Icon className="size-5" aria-hidden="true" />
            <span className="max-w-full truncate">{item.label}</span>
            {updateDot ? <span className={cn(DOT_CLASS, "bg-destructive")} aria-hidden="true" /> : null}
          </a>
        );
      })}
      {more.length > 0 ? (
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetTrigger
            aria-current={moreActive ? "page" : undefined}
            aria-label={["More", waiting ? `${pendingApprovals} waiting` : null, updateAvailable ? "update available" : null]
              .filter(Boolean)
              .join(", ")}
            className={cn(tabClass(moreActive), "relative")}
          >
            <Menu className="size-5" aria-hidden="true" />
            <span>More</span>
            {waiting || updateAvailable ? (
              <span className={cn(DOT_CLASS, updateAvailable ? "bg-destructive" : "bg-primary")} aria-hidden="true" />
            ) : null}
          </SheetTrigger>
          <SheetContent side="bottom" className="gap-0">
            <SheetHeader className="pb-2">
              <SheetTitle>More</SheetTitle>
              <SheetDescription className="sr-only">Everything else in Lumogis.</SheetDescription>
            </SheetHeader>
            <ul className="m-0 flex list-none flex-col gap-1 px-4 pb-2">
              {more.map((item) => {
                const Icon = item.icon;
                const active = item.key === activeKey;
                const badge = item.key === "approvals" && waiting ? pendingApprovals : undefined;
                return (
                  <li key={item.key}>
                    <a
                      href={item.href}
                      aria-current={active ? "page" : undefined}
                      onClick={go(item.href)}
                      className={cn(
                        "flex min-h-12 items-center gap-3 rounded-md px-3 text-sm font-medium no-underline outline-none focus-visible:ring-3 focus-visible:ring-ring",
                        active ? "bg-accent-soft text-accent-text hover:text-accent-text" : "text-foreground hover:bg-muted hover:text-foreground",
                      )}
                    >
                      <Icon className="size-5" aria-hidden="true" />
                      <span className="flex-1">{item.label}</span>
                      {badge !== undefined ? (
                        <Badge variant="secondary" className="tabular-nums" aria-label={`${badge} waiting`}>
                          {badge}
                        </Badge>
                      ) : null}
                    </a>
                  </li>
                );
              })}
              {canPrompt && !platform.standalone ? (
                <li>
                  {/* LUM-988: phones have no account menu, so the browser's install prompt lives here. */}
                  <button
                    type="button"
                    onClick={() => {
                      void promptInstall();
                      setOpen(false);
                    }}
                    className="flex min-h-12 w-full items-center gap-3 rounded-md px-3 text-left text-sm font-medium text-foreground outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring"
                  >
                    <Download className="size-5" aria-hidden="true" />
                    <span className="flex-1">{INSTALL_COPY.menuInstall}</span>
                  </button>
                </li>
              ) : null}
              <li>
                {/* LUM-1009: Help opens the household docs in a new tab. */}
                <a
                  href={HELP_START_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex min-h-12 items-center gap-3 rounded-md px-3 text-sm font-medium text-foreground no-underline outline-none hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring"
                >
                  <CircleHelp className="size-5" aria-hidden="true" />
                  <span className="flex-1">Help</span>
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              </li>
              {user ? (
                <li className="mt-1 border-t border-border pt-2">
                  <div className="truncate px-3 pb-1 text-xs text-muted-foreground">{user.email}</div>
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      requestSignOut();
                    }}
                    className="flex min-h-12 w-full items-center gap-3 rounded-md px-3 text-left text-sm font-medium text-destructive outline-none hover:bg-destructive/10 focus-visible:ring-3 focus-visible:ring-ring"
                  >
                    <LogOut className="size-5" aria-hidden="true" />
                    Sign out
                  </button>
                </li>
              ) : null}
            </ul>
          </SheetContent>
        </Sheet>
      ) : null}
    </nav>
  );
}
