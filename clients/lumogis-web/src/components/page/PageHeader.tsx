// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every page starts the same way (LUM-993): one title, one line saying what the
// page is for, an optional (i), and at most one main action.
import type { ReactNode, Ref } from "react";

import { InfoTip } from "./InfoTip";

export interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  info?: ReactNode;
  /** The docs page the (i) links to (LUM-1009). Required: every page has an (i). Use
   *  `pageDocs(key)`, or `HELP_START_URL` for a page with no closer doc. */
  docs: string;
  action?: ReactNode;
  /** For pages that move focus to their title (SourcesView, LUM-282). */
  headingRef?: Ref<HTMLHeadingElement>;
  headingTabIndex?: number;
  /** Embedded views render no header of their own (one h1 per page). */
  hidden?: boolean;
}

export function PageHeader({
  title,
  description,
  info,
  docs,
  action,
  headingRef,
  headingTabIndex,
  hidden = false,
}: PageHeaderProps): JSX.Element | null {
  if (hidden) return null;
  return (
    <header data-slot="page-header" className="mb-6 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 space-y-1.5">
        <div data-slot="page-header-title" className="flex items-center gap-1">
          <h1 ref={headingRef} tabIndex={headingTabIndex} className="m-0 min-w-0 break-words text-2xl font-semibold tracking-tight">
            {title}
          </h1>
          <InfoTip about={title} docs={docs}>
            {info}
          </InfoTip>
        </div>
        {description ? <p className="m-0 max-w-prose text-sm text-muted-foreground">{description}</p> : null}
      </div>
      {action ? <div className="shrink-0">{action}</div> : null}
    </header>
  );
}
