// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The model's thinking, folded away above an answer (LUM-1013). Collapsed by
// default; one button opens and closes it. Not a live region: the thinking
// streams in silently and a screen reader reads it only when the reader opens it.
// The text is shown as plain text, never as markdown or HTML, so a model cannot
// put links or markup in it. Hidden entirely when the member turned it off in
// Settings → Look and feel (per device).

import { useId, useState } from "react";
import { ChevronRight } from "lucide-react";

import { useThinkingShown } from "../../design/thinkingShown";
import { Button } from "../../components/ui/button";
import { cn } from "@/lib/utils";

export interface ThinkingBlockProps {
  text: string;
  /** The answer is still being written. */
  streaming: boolean;
  /** Some of the answer text has arrived. */
  answerStarted: boolean;
}

function thinkingLabel(streaming: boolean, answerStarted: boolean): string {
  if (streaming && !answerStarted) return "Thinking…";
  return answerStarted ? "Thought it through" : "Thinking so far";
}

export function ThinkingBlock({ text, streaming, answerStarted }: ThinkingBlockProps): JSX.Element | null {
  const [shown] = useThinkingShown();
  const [open, setOpen] = useState(false);
  const panelId = useId();
  if (!shown || text.trim() === "") return null;
  return (
    <div className="flex w-full flex-col gap-1" data-testid="thinking-block">
      <Button
        type="button"
        variant="ghost"
        size="xs"
        className="h-auto w-fit gap-1 px-1 py-0.5 text-xs font-normal text-muted-foreground"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
      >
        <ChevronRight aria-hidden="true" className={cn("size-3.5 transition-transform", open && "rotate-90")} />
        {thinkingLabel(streaming, answerStarted)}
      </Button>
      <div
        id={panelId}
        hidden={!open}
        className="max-h-64 overflow-y-auto whitespace-pre-wrap border-l pl-3 text-xs text-muted-foreground"
        data-testid="thinking-text"
      >
        {text}
      </div>
    </div>
  );
}
