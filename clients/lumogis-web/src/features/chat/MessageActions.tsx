// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The action row under a chat message (LUM-1015, icon row in LUM-1047). Presentational: the
// page decides which actions a message allows and passes the flags.
//
// An answer's row is always visible: version switcher, Cut off badge, Continue, Copy, Read
// aloud, thumbs, Regenerate and "More actions" (the model's name and Fork). Your own message
// shows Copy and Edit on hover or focus-within on desktop, and on touch after a tap or long
// press on the bubble (`revealed`). It hides with `opacity`, not `display`, so screen readers
// and the keyboard still reach it; on touch a hidden row ignores taps (`pointer-events-none`)
// until revealed or focused, so the first tap under a question never runs an invisible Edit.
// An unsent question's row (Retry) is always visible and tappable.

import { Check, Cloud, Copy, GitFork, MoreHorizontal, Pencil, RotateCcw, Square, Volume2 } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "../../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { RatingButtons, type Rating } from "./RatingButtons";

export interface MessageActionsProps {
  role: "user" | "assistant";
  canCopy: boolean;
  onCopy(): void;
  canRegenerate: boolean;
  regenerateLabel: "Regenerate" | "Retry";
  onRegenerate(): void;
  canEdit: boolean;
  onEdit(): void;
  canContinue: boolean;
  onContinue(): void;
  cutOff: boolean;
  copied: boolean;
  /** The clipboard refused the last Copy. */
  copyFailed?: boolean;
  /** LUM-1014: "Fork from here" on a saved answer (in "More actions"). */
  canFork?: boolean;
  onFork?(): void;
  /** LUM-1014: the "‹ 2/3 ›" switcher for regenerated answers, shown first in the row. */
  answerBranch?: ReactNode;
  /** Read aloud: rendered only when `available` (an on-device voice exists). */
  readAloud?: { available: boolean; speaking: boolean; onToggle(): void };
  /** Thumbs: rendered only when given (a saved, finished answer of a writable chat). */
  rating?: { value: Rating; busy: boolean; onChange(next: Rating): void };
  /** "Answered by …" in "More actions" (an answer with no route: saved before routing). */
  modelText?: string | null;
  /**
   * LUM-878: "Answered on this computer · Llama" (or online) and why, in "More actions".
   * Replaces `modelText` when given.
   */
  routeText?: { where: string; reason: string | null } | null;
  /** LUM-878: "Ask online" under a local Auto answer (a cloud icon); rendered only when given. */
  onAskOnline?: (() => void) | null;
  /** A touch tap or long press on the question showed its row. */
  revealed?: boolean;
  /** The question never reached Core: its row (Retry) stays visible. */
  unsent?: boolean;
}

export function MessageActions(props: MessageActionsProps) {
  const { role, canCopy, canRegenerate, canEdit, canContinue, cutOff, copied } = props;
  const canFork = props.canFork === true;
  const answerBranch = props.answerBranch ?? null;
  const routeText = role === "assistant" ? (props.routeText ?? null) : null;
  const modelText = role === "assistant" && routeText === null ? (props.modelText ?? null) : null;
  const askOnline = role === "assistant" ? (props.onAskOnline ?? null) : null;
  const showMore = role === "assistant" && (canFork || modelText !== null || routeText !== null);
  const readAloud = props.readAloud?.available === true ? props.readAloud : null;
  const rating = props.rating ?? null;
  if (
    !canCopy &&
    !canRegenerate &&
    !canEdit &&
    !canContinue &&
    !cutOff &&
    !showMore &&
    askOnline === null &&
    readAloud === null &&
    rating === null &&
    answerBranch === null
  ) {
    return null;
  }
  const revealed = props.revealed === true;
  const unsent = props.unsent === true;
  const copyName = copied ? "Copied" : props.copyFailed === true ? "Couldn't copy" : "Copy";
  const isAnswer = role === "assistant";

  const rowClass = isAnswer
    ? "opacity-100"
    : unsent
      ? "opacity-100"
      : "opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 data-[revealed=true]:opacity-100 pointer-coarse:pointer-events-none pointer-coarse:data-[revealed=true]:pointer-events-auto pointer-coarse:focus-within:pointer-events-auto";

  const icon = (
    name: string,
    node: ReactNode,
    onClick: () => void,
    extra?: { pressed?: boolean; disabled?: boolean },
  ) => (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={name}
      title={name}
      aria-pressed={extra?.pressed}
      disabled={extra?.disabled}
      onClick={onClick}
    >
      {node}
    </Button>
  );

  return (
    <div
      className={cn("flex flex-wrap items-center gap-1 pt-1", rowClass)}
      data-testid="message-actions"
      data-role={role}
      data-revealed={revealed ? "true" : "false"}
    >
      {answerBranch}
      {cutOff ? (
        <span
          className="rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground"
          data-testid="cut-off-badge"
        >
          Cut off
        </span>
      ) : null}
      {canContinue ? (
        <Button variant="ghost" size="sm" onClick={props.onContinue}>
          Continue
        </Button>
      ) : null}
      {canCopy ? icon(copyName, copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />, props.onCopy) : null}
      {isAnswer && readAloud !== null
        ? icon(
            readAloud.speaking ? "Stop reading" : "Read aloud",
            readAloud.speaking ? <Square className="fill-current" aria-hidden="true" /> : <Volume2 aria-hidden="true" />,
            readAloud.onToggle,
            { pressed: readAloud.speaking },
          )
        : null}
      {isAnswer && rating !== null ? (
        <RatingButtons value={rating.value} busy={rating.busy} onChange={rating.onChange} />
      ) : null}
      {isAnswer && canRegenerate
        ? icon(props.regenerateLabel, <RotateCcw aria-hidden="true" />, props.onRegenerate)
        : null}
      {askOnline !== null ? icon("Ask online", <Cloud aria-hidden="true" />, askOnline) : null}
      {canEdit ? icon("Edit", <Pencil aria-hidden="true" />, props.onEdit) : null}
      {!isAnswer && canRegenerate ? (
        <Button variant="ghost" size="sm" onClick={props.onRegenerate}>
          {props.regenerateLabel}
        </Button>
      ) : null}
      {showMore ? (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button type="button" variant="ghost" size="icon-sm" aria-label="More actions" title="More actions" />}
          >
            <MoreHorizontal aria-hidden="true" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-auto min-w-48">
            {routeText !== null ? (
              <DropdownMenuGroup>
                <DropdownMenuLabel data-testid="answer-model">{routeText.where}</DropdownMenuLabel>
                {routeText.reason !== null ? (
                  <DropdownMenuLabel className="font-normal text-muted-foreground" data-testid="answer-route-reason">
                    {routeText.reason}
                  </DropdownMenuLabel>
                ) : null}
              </DropdownMenuGroup>
            ) : modelText !== null ? (
              <DropdownMenuGroup>
                <DropdownMenuLabel data-testid="answer-model">Answered by {modelText}</DropdownMenuLabel>
              </DropdownMenuGroup>
            ) : null}
            {canFork ? (
              <DropdownMenuItem onClick={() => props.onFork?.()}>
                <GitFork aria-hidden="true" />
                Fork from here
              </DropdownMenuItem>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      ) : null}
    </div>
  );
}
