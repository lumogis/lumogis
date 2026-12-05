// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Under a finished answer (LUM-1013): a folded list of the searches and tools it used.
// Core writes the step labels; the page never shows a tool's arguments or results. Not a
// live region. The model's name moved into the answer's "More actions" menu (LUM-1047).

import { useId, useState } from "react";
import { ChevronRight } from "lucide-react";

import type { MessageStep } from "../../api/chat";
import { stepText } from "./answerMeta";
import { Button } from "../../components/ui/button";
import { cn } from "@/lib/utils";

export interface AnswerFooterProps {
  steps: readonly MessageStep[];
}

export function AnswerFooter({ steps }: AnswerFooterProps): JSX.Element | null {
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (steps.length === 0) return null;
  return (
    <div className="flex w-full flex-col gap-1 text-xs text-muted-foreground" data-testid="answer-footer">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {steps.length > 0 ? (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            className="h-auto gap-1 px-1 py-0.5 text-xs font-normal text-muted-foreground"
            aria-expanded={open}
            aria-controls={listId}
            onClick={() => setOpen((o) => !o)}
          >
            <ChevronRight aria-hidden="true" className={cn("size-3.5 transition-transform", open && "rotate-90")} />
            Searches and tools used
          </Button>
        ) : null}
      </div>
      {steps.length > 0 ? (
        <ol id={listId} hidden={!open} className="m-0 list-decimal pl-5" data-testid="answer-steps">
          {steps.map((s, i) => (
            <li key={`${i}-${s.label}`}>{stepText(s)}</li>
          ))}
        </ol>
      ) : null}
    </div>
  );
}
