// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One fact on What Lumogis knows about you (LUM-1222): its text, where it came from, and for the
// member's own facts Correct, Share and Delete.

import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import type { Fact } from "../../api/facts";
import { charCount } from "../../api/memberInstructions";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function Source({ fact }: { fact: Fact }): JSX.Element {
  if (!fact.mine) return <>Shared by {fact.shared_by ?? "another member"}, {day(fact.said_at)}</>;
  const { kind, conversation_id: chat, title } = fact.source;
  const head = kind === "typed" ? "You added this" : kind === "told" ? "You told Lumogis" : "Lumogis noticed this";
  return (
    <>
      {head}
      {kind === "typed" ? null : chat == null ? (
        // Core sends no chat once it is deleted.
        " in a chat you deleted"
      ) : (
        <>
          {" in "}
          <Link to={`/chat/${encodeURIComponent(chat)}`} className="underline underline-offset-2">
            {title || "a chat"}
          </Link>
        </>
      )}
      , {day(fact.said_at)}
    </>
  );
}

export function FactRow({
  fact,
  limit,
  busy,
  onCorrect,
  onShare,
  onDelete,
}: {
  fact: Fact;
  limit: number;
  busy: boolean;
  /** Resolves true when saved. */
  onCorrect: (text: string) => Promise<boolean>;
  onShare: (shared: boolean) => void;
  onDelete: () => void;
}): JSX.Element {
  const [draft, setDraft] = useState<string | null>(null);
  const correctRef = useRef<HTMLButtonElement>(null);
  // `Input` passes no ref on React 18: found through the row.
  const rowRef = useRef<HTMLLIElement>(null);
  const editing = draft !== null;
  const wasEditing = useRef(false);
  useEffect(() => {
    if (editing) rowRef.current?.querySelector("input")?.focus();
    else if (wasEditing.current) correctRef.current?.focus();
    wasEditing.current = editing;
  }, [editing]);
  const tooLong = editing && charCount(draft.trim()) > limit;

  async function save(): Promise<void> {
    if (draft === null || draft.trim() === "" || tooLong || busy) return;
    if (draft.trim() === fact.text || (await onCorrect(draft.trim()))) setDraft(null);
  }

  return (
    <li ref={rowRef} className="flex flex-col gap-2 border-b py-3 last:border-b-0" data-testid="fact-row" data-fact-id={fact.id}>
      {editing ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <Input
            aria-label="Correct this fact"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setDraft(null);
            }}
          />
          {tooLong ? (
            <p role="alert" className="m-0 text-sm text-destructive">Too long: keep it to {limit} characters.</p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" size="sm" disabled={busy || draft.trim() === "" || tooLong}>
              Save
            </Button>
            <Button type="button" size="sm" variant="outline" onClick={() => setDraft(null)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <p className="m-0 text-sm break-words">{fact.text}</p>
      )}
      <p className="m-0 text-xs break-words text-muted-foreground">
        <Source fact={fact} />
        {fact.mine && fact.shared ? " · Shared with the household" : ""}
      </p>
      {fact.mine && !editing ? (
        <div className="flex flex-wrap gap-2">
          <Button
            ref={correctRef}
            type="button"
            size="sm"
            variant="outline"
            aria-label={`Correct: ${fact.text}`}
            onClick={() => setDraft(fact.text)}
          >
            Correct
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            aria-label={`${fact.shared ? "Stop sharing" : "Share"}: ${fact.text}`}
            onClick={() => onShare(!fact.shared)}
          >
            {fact.shared ? "Stop sharing" : "Share"}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="destructive"
            disabled={busy}
            aria-label={`Delete: ${fact.text}`}
            onClick={onDelete}
          >
            Delete
          </Button>
        </div>
      ) : null}
    </li>
  );
}
