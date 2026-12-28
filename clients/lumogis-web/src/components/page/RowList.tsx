// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One row style for lists of places and things (LUM-1081): a card of rows, each
// one a link at least 44 px tall with an icon, a title, a quiet second line and
// a chevron. The Settings index and the Library use it; new lists use it too.
//
// `min-h-14`, never `min-h-11`: the root text size is 15 px, so min-h-14 is
// 52.5 px and min-h-11 would be 41 px, under the 44 px touch target.
//
// Follow-up outcome (in code): the ten hand-rolled `divide-y` lists in the admin
// and Settings views move onto this when they are next touched.

import { ChevronRight, type LucideIcon } from "lucide-react";
import { type ReactNode } from "react";
import { Link } from "react-router-dom";

import { cn } from "cn";

export interface RowListProps {
  children: ReactNode;
  className?: string;
  "data-testid"?: string;
  "aria-label"?: string;
}

export function RowList({
  children,
  className,
  "data-testid": testId,
  "aria-label": ariaLabel,
}: RowListProps): JSX.Element {
  return (
    <ul
      role="list"
      data-testid={testId}
      aria-label={ariaLabel}
      className={cn(
        "m-0 flex list-none flex-col divide-y divide-border overflow-hidden rounded-xl border border-border bg-card p-0",
        className,
      )}
    >
      {children}
    </ul>
  );
}

export interface RowProps {
  /** Makes the row a link and shows the chevron. Without it the row is plain. */
  to?: string;
  icon: LucideIcon;
  /** Text, or text with parts marked (a search result). */
  title: ReactNode;
  /** Settings titles never truncate; the Library's do (with the full name in `title`). */
  truncateTitle?: boolean;
  /** After the title on the first line, never shrunk. */
  badge?: ReactNode;
  /** The quiet second line, truncated. */
  description?: ReactNode;
  descriptionTestId?: string;
  /** Let the second line wrap instead of truncating (the Library: a red status must not be clipped). */
  wrapDescription?: boolean;
  trailing?: ReactNode;
  ariaLabel?: string;
  /** Put on the `<li>`. */
  dataAttrs?: { [k: `data-${string}`]: string | number | undefined };
}

const LINK_CLASS =
  "flex min-h-14 items-center gap-3 px-4 py-2.5 text-foreground no-underline outline-none hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring focus-visible:ring-inset";
const PLAIN_CLASS = "flex min-h-14 items-center gap-3 px-4 py-2.5 text-foreground";

export function Row({
  to,
  icon: Icon,
  title,
  truncateTitle = false,
  badge,
  description,
  descriptionTestId,
  wrapDescription = false,
  trailing,
  ariaLabel,
  dataAttrs,
}: RowProps): JSX.Element {
  const titleSpan = (
    <span
      className={cn("text-sm font-medium", truncateTitle ? "truncate" : "break-words")}
      title={truncateTitle && typeof title === "string" ? title : undefined}
    >
      {title}
    </span>
  );
  const inner = (
    <>
      <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="flex min-w-0 flex-1 flex-col">
        {badge ? (
          <span className="flex min-w-0 items-center gap-2">
            {titleSpan}
            <span className="shrink-0">{badge}</span>
          </span>
        ) : (
          titleSpan
        )}
        {description ? (
          <span
            className={cn("text-xs text-muted-foreground", wrapDescription ? "break-words" : "truncate")}
            data-testid={descriptionTestId}
          >
            {description}
          </span>
        ) : null}
      </span>
      {trailing}
      {to ? <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" /> : null}
    </>
  );
  return (
    <li {...dataAttrs}>
      {to ? (
        <Link to={to} aria-label={ariaLabel} className={LINK_CLASS}>
          {inner}
        </Link>
      ) : (
        <div className={PLAIN_CLASS}>
          {inner}
        </div>
      )}
    </li>
  );
}
