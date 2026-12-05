// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The (i) help popover (LUM-993). Help text style: say what it does, then why
// or what follows, in at most two short sentences. LUM-1009: an optional `docs` link
// ("More in the help pages") sends the household to the page's docs on GitHub, in a new tab.
import { Info } from "lucide-react";
import type { ReactNode } from "react";

import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

export interface InfoTipProps {
  about: string;
  children?: ReactNode;
  /** The docs page for this surface; adds a "More in the help pages" link. */
  docs?: string;
}

export function InfoTip({ about, children, docs }: InfoTipProps): JSX.Element {
  return (
    <Popover>
      <PopoverTrigger
        aria-label={`About ${about}`}
        className="inline-flex size-7 shrink-0 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring pointer-coarse:size-[44px]"
      >
        <Info className="size-4" aria-hidden="true" />
      </PopoverTrigger>
      <PopoverContent align="start" className="leading-snug">
        {children}
        {docs ? (
          <p className={children ? "m-0 mt-2" : "m-0"}>
            <a
              href={docs}
              target="_blank"
              rel="noopener noreferrer"
              className="text-accent-text underline underline-offset-2"
            >
              More in the help pages
              <span className="sr-only"> (opens in a new tab)</span> ↗
            </a>
          </p>
        ) : null}
      </PopoverContent>
    </Popover>
  );
}
