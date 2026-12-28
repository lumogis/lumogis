// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What every group on the Search page shares: a labelled section with one heading, its status
// lines and its "Show all".

import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";

export const HINT = "m-0 text-sm text-muted-foreground";
const SHOW_ALL =
  "inline-flex min-h-9 items-center self-start text-sm text-accent-text underline underline-offset-2 pointer-coarse:min-h-[44px]";

export function SearchGroup({ title, label, children }: { title: string; label: string; children: ReactNode }): JSX.Element {
  return (
    <section aria-label={label} className="flex min-w-0 flex-col gap-3">
      <h2 className="m-0 text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export function GroupError({ message, onRetry }: { message: string; onRetry(): void }): JSX.Element {
  return (
    <div className="flex flex-wrap items-center gap-2" role="alert">
      <p className="m-0 text-sm">{message}</p>
      <Button type="button" size="sm" variant="outline" className="pointer-coarse:min-h-[44px]" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}

/** Narrows the page to one kind. */
export function ShowAllButton({ children, onClick }: { children: ReactNode; onClick(): void }): JSX.Element {
  return (
    <Button type="button" variant="link" className={`${SHOW_ALL} h-auto px-0`} onClick={onClick}>
      {children}
    </Button>
  );
}

/** Opens the kind's own page. */
export function ShowAllLink({ to, children }: { to: string; children: ReactNode }): JSX.Element {
  return (
    <Link to={to} className={SHOW_ALL}>
      {children}
    </Link>
  );
}
