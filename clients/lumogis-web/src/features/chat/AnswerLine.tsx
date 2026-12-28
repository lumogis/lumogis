// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one calm line under a finished answer (LUM-1037): where it ran and whose things it
// used ("At home · used 2 household items and 1 of yours"). With sources, the line is a
// button that opens them, grouped Yours / Household. The icon replaces the house or cloud
// that used to sit in the answer header (RouteIcon, still used in Settings): it is
// decorative here because the line's words are its name. Not a live region.

import { useId, useState } from "react";
import { ChevronDown, Cloud, House, TriangleAlert } from "lucide-react";

import type { ChatRoute } from "../../api/chat";
import type { ModelDescriptor } from "../../api/models";
import { Button } from "../../components/ui/button";
import { answerLineText } from "./answerMeta";
import { SourcePills } from "./SourcePills";
import { sourceCounts, type SourceItem } from "./sourceNames";

export function AnswerLine({
  route,
  model,
  catalog,
  sources,
}: {
  route: ChatRoute | null;
  model: string | null;
  catalog: readonly ModelDescriptor[];
  sources: SourceItem[];
}): JSX.Element | null {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const line = answerLineText(route, model, catalog, sourceCounts(sources));
  if (line === null) return null;
  const hasSources = sources.length > 0;
  const Icon = route?.path === "cloud" || route?.path === "cleaned" ? Cloud : route?.path === "local" ? House : null;
  const warning = route?.kept_local_sent === true;
  const content = (
    <>
      {Icon !== null ? <Icon className="size-3" aria-hidden="true" /> : null}
      {warning ? <TriangleAlert className="size-3 text-amber-600 dark:text-amber-500" aria-hidden="true" /> : null}
      <span>{line.text}</span>
      {hasSources ? (
        <ChevronDown className={`size-3 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
      ) : null}
    </>
  );
  const common = {
    "data-testid": "answer-line",
    "data-path": route?.path ?? "unknown",
    "data-warning": warning ? "true" : "false",
  } as const;
  if (!hasSources) {
    return (
      <p
        className="m-0 inline-flex items-center gap-1 pt-1 text-xs text-muted-foreground"
        aria-label={line.label}
        {...common}
      >
        {content}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-1 pt-1">
      <Button
        type="button"
        variant="ghost"
        size="xs"
        className="w-fit gap-1 text-muted-foreground"
        aria-expanded={open}
        aria-controls={panelId}
        aria-label={line.label}
        onClick={() => setOpen((v) => !v)}
        {...common}
      >
        {content}
      </Button>
      <div id={panelId} hidden={!open} data-testid="answer-line-sources">
        <SourcePills items={sources} grouped />
      </div>
    </div>
  );
}
