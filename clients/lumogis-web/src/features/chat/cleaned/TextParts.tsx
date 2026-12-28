// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shared by the online preview and "See what was sent" (LUM-1127).

import { ChevronRight } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export const TEXT_BOX = "rounded-lg border border-border bg-background p-3 text-sm leading-6 break-words whitespace-pre-wrap";

export function SmallHeading({ children }: { children: ReactNode }): JSX.Element {
  return <h3 className="m-0 text-sm font-medium">{children}</h3>;
}

/** The message character for character, folded away. */
export function ExactMessage({ system, text }: { system: string; text: string }): JSX.Element {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="w-fit gap-1 px-1 text-muted-foreground"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
      >
        <ChevronRight aria-hidden="true" className={cn("size-3.5 transition-transform", open && "rotate-90")} />
        The exact message
      </Button>
      <div id={id} hidden={!open} className="flex flex-col gap-2">
        <div className={TEXT_BOX} data-testid="exact-text">
          {text}
        </div>
        <p className="m-0 text-xs text-muted-foreground">Lumogis adds this instruction for the online model:</p>
        <div className={cn(TEXT_BOX, "text-xs leading-5")} data-testid="exact-system">
          {system}
        </div>
      </div>
    </div>
  );
}
