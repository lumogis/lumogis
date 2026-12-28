// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The admin's version corner at the foot of the sidebar (LUM-1080). Expanded: a
// muted "Lumogis v0.17.0" line under the account row, with a red mark when a newer
// release is out. Collapsed: an info icon with a tooltip and a red dot. Either opens
// a small popover naming the new version, with links to the release notes and to
// Settings → Health and backups. Presentational: the caller renders it only for an
// admin whose update-status request answered. The Health card's Dismiss does not
// apply here; the mark stays until the server runs the new release.

import { CircleAlert, Info } from "lucide-react";
import { useState, type MouseEvent } from "react";

import {
  displayVersion,
  hasUpdate,
  safeReleaseUrl,
  type UpdateStatusResponse,
} from "../../api/adminUpdateStatus";
import { Button } from "../ui/button";
import {
  Popover,
  PopoverContent,
  PopoverDescription,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from "../ui/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "../ui/tooltip";

import { isPlainLeftClick } from "./plainClick";

const HEALTH_HREF = "/settings/health";
const LINK_CLASS = "text-accent-text underline underline-offset-2";

export interface VersionCornerProps {
  status: UpdateStatusResponse;
  collapsed: boolean;
  onNavigate: (href: string) => void;
}

export function VersionCorner({ status, collapsed, onNavigate }: VersionCornerProps): JSX.Element {
  const [open, setOpen] = useState(false);
  const v = displayVersion(status.current_version);
  const update = hasUpdate(status);
  // The name starts with the visible text, so voice control can say "Lumogis v…".
  const label = `Lumogis v${v}${update ? ", update available" : ""}`;

  const content = (
    <PopoverContent side={collapsed ? "right" : "top"} align="start" className="leading-snug">
      <PopoverBody status={status} version={v} update={update} onNavigate={onNavigate} close={() => setOpen(false)} />
    </PopoverContent>
  );

  if (!collapsed) {
    return (
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          aria-label={label}
          data-testid="version-corner"
          className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-muted-foreground outline-none transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring pointer-coarse:min-h-[44px]"
        >
          <span className="min-w-0 truncate">Lumogis v{v}</span>
          {update ? (
            <CircleAlert
              className="size-3.5 shrink-0 text-destructive"
              aria-hidden="true"
              data-testid="version-corner-alert"
            />
          ) : null}
        </PopoverTrigger>
        {content}
      </Popover>
    );
  }

  // The tooltip wraps a span (as NavRow does), so the two Base UI triggers never share
  // one element; it is switched off while the popover is open so it cannot cover it.
  return (
    <div className="flex justify-center">
      <Popover open={open} onOpenChange={setOpen}>
        <Tooltip disabled={open}>
          <TooltipTrigger render={<span className="relative block w-fit" />}>
            <PopoverTrigger
              aria-label={label}
              data-testid="version-corner"
              render={<Button variant="ghost" size="icon-sm" className="text-muted-foreground" />}
            >
              <Info className="size-[18px]" aria-hidden="true" />
            </PopoverTrigger>
            {update ? (
              <span
                className="pointer-events-none absolute top-1 right-1 size-2 rounded-full bg-destructive"
                aria-hidden="true"
                data-testid="version-corner-dot"
              />
            ) : null}
          </TooltipTrigger>
          <TooltipContent side="right">
            Lumogis v{v}
            {update ? " — update available" : ""}
          </TooltipContent>
        </Tooltip>
        {content}
      </Popover>
    </div>
  );
}

function PopoverBody({
  status,
  version,
  update,
  onNavigate,
  close,
}: {
  status: UpdateStatusResponse;
  version: string;
  update: boolean;
  onNavigate: (href: string) => void;
  close: () => void;
}): JSX.Element {
  if (!update) {
    return (
      <PopoverHeader>
        <PopoverTitle>Lumogis {version}</PopoverTitle>
        {/* With the check off, failed or unable to compare (error set), say nothing about updates. */}
        {status.checked && !status.error ? <PopoverDescription>This is the latest version.</PopoverDescription> : null}
      </PopoverHeader>
    );
  }
  const releaseUrl = safeReleaseUrl(status.release_url);
  const title = status.latest_version
    ? `Lumogis ${displayVersion(status.latest_version)} is out`
    : "A newer Lumogis is out";
  return (
    <>
      <PopoverHeader>
        <PopoverTitle>{title}</PopoverTitle>
        <PopoverDescription>You are running {version}.</PopoverDescription>
      </PopoverHeader>
      <p className="m-0 flex flex-wrap gap-x-4 gap-y-1">
        {releaseUrl ? (
          <a href={releaseUrl} target="_blank" rel="noopener noreferrer" className={LINK_CLASS}>
            What's new
            <span className="sr-only"> (opens in a new tab)</span> ↗
          </a>
        ) : null}
        <a
          href={HEALTH_HREF}
          className={LINK_CLASS}
          onClick={(e: MouseEvent<HTMLAnchorElement>) => {
            // Let the browser handle new-tab clicks; everything else stays in the app.
            if (!isPlainLeftClick(e)) return;
            e.preventDefault();
            close();
            onNavigate(HEALTH_HREF);
          }}
        >
          How to update
        </a>
      </p>
    </>
  );
}
