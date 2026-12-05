// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Settings frame (LUM-993 Pass 3, Decisions 5 and 6). A container query on
// this wrapper, not the viewport: when the Settings area is at least 720 px
// wide, a 240 px menu sits beside the page; narrower, /settings shows the
// grouped index and each page shows a "Settings" back link instead.
// For developers appears only for admins with "Show developer tools" on (the
// switch sits at the foot of the menu). Optional parts (Email, Feeds, Paperless,
// Knowledge graph) follow `me/shell` (LUM-1061): hidden while it loads.

import { ChevronLeft } from "lucide-react";
import { Link, NavLink, Outlet, useMatch } from "react-router-dom";

import { useUser } from "../../auth/AuthProvider";
import { useShellQuery } from "../../api/meShell";
import { useDevToolsShown } from "../../design/devTools";
import { cn } from "@/lib/utils";
import { DevToolsSwitch } from "./DevToolsSwitch";
import { listedGroups, rowTitle, type SettingsEntry, type Viewer } from "./settingsNav";

function MenuItem({ entry, viewer }: { entry: SettingsEntry; viewer: Viewer }): JSX.Element {
  const Icon = entry.icon;
  return (
    <NavLink
      to={`/settings/${entry.slug}`}
      className={({ isActive }) =>
        cn(
          "flex min-h-9 items-center gap-2.5 rounded-md px-2.5 text-sm no-underline outline-none focus-visible:ring-3 focus-visible:ring-ring/50 pointer-coarse:min-h-[44px]",
          isActive
            ? "bg-accent-soft font-medium text-accent-text hover:text-accent-text"
            : "text-muted-foreground hover:bg-muted hover:text-foreground",
        )
      }
    >
      <Icon className="size-4 shrink-0" aria-hidden="true" />
      <span className="min-w-0 truncate">{rowTitle(entry, viewer)}</span>
    </NavLink>
  );
}

function GroupHeading({ children, id }: { children: string; id: string }): JSX.Element {
  return (
    <h2 id={id} className="m-0 px-2.5 pb-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
      {children}
    </h2>
  );
}

export function SettingsLayout(): JSX.Element {
  const user = useUser();
  const [devTools] = useDevToolsShown();
  const shell = useShellQuery();
  const viewer: Viewer = { isAdmin: user?.role === "admin", devTools, shell };
  const onPage = useMatch("/settings/:slug") !== null;
  const groups = listedGroups(viewer);

  return (
    <div className="@container/settings" data-testid="settings-layout">
      <div className="flex flex-col gap-6 @min-[720px]/settings:grid @min-[720px]/settings:grid-cols-[240px_minmax(0,1fr)] @min-[720px]/settings:gap-8">
        <nav aria-label="Settings" className="hidden flex-col gap-4 @min-[720px]/settings:flex">
          {groups.map(({ group, entries }) => (
            <section key={group.id} aria-labelledby={`settings-nav-${group.id}`} className="flex flex-col gap-0.5">
              <GroupHeading id={`settings-nav-${group.id}`}>{group.title}</GroupHeading>
              {entries.map((e) => (
                <MenuItem key={e.slug} entry={e} viewer={viewer} />
              ))}
            </section>
          ))}
          {viewer.isAdmin ? <DevToolsSwitch className="border-t border-border px-2.5 pt-3" /> : null}
        </nav>

        {/* LUM-1048 (P7): below 720 px a subpage gets a sheet-style header: a round back
            button on the left (still named "Settings") and the page's h1 centred in the same
            row (ui.css, `[data-settings-subpage]`). It stays a routed page. */}
        <div className="relative min-w-0 max-w-3xl" data-settings-subpage={onPage ? "" : undefined}>
          {onPage ? (
            <Link
              to="/settings"
              aria-label="Settings"
              title="Settings"
              className="absolute top-0 left-0 z-10 inline-flex size-[44px] items-center justify-center rounded-full border border-border bg-card text-foreground no-underline shadow-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50 @min-[720px]/settings:hidden"
            >
              <ChevronLeft className="size-5" aria-hidden="true" />
            </Link>
          ) : null}
          <Outlet context={viewer} />
        </div>
      </div>
    </div>
  );
}
