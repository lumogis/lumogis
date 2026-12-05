// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Inline edit box for a saved question (LUM-1015). Esc inside it cancels and does
// not reach the page-level Esc handler (which would stop a running answer).

import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { Button } from "../../components/Button";

export const EDIT_WARNING_COPY = "Replies after this message will be replaced.";
/** Saved chats (LUM-1014): an edit adds a version; nothing is replaced. */
export const EDIT_KEEPS_BOTH_COPY =
  "Your earlier version is kept. Use the arrows to switch back. To remove it, delete the chat.";

export interface EditQuestionProps {
  initialText: string;
  /** True when the question is not the last one, so later replies would be replaced. */
  showWarning: boolean;
  /** What the note says; defaults to the temporary-chat wording ({@link EDIT_WARNING_COPY}). */
  warning?: string;
  onSend(text: string): void;
  onCancel(): void;
}

export function EditQuestion({
  initialText,
  showWarning,
  warning = EDIT_WARNING_COPY,
  onSend,
  onCancel,
}: EditQuestionProps) {
  const [text, setText] = useState(initialText);
  const ref = useRef<HTMLTextAreaElement>(null);
  const trimmed = text.trim();

  useEffect(() => {
    const el = ref.current;
    if (el === null) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, []);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>): void => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      onCancel();
    }
  };

  return (
    <div className="flex w-full flex-col gap-2" data-slot="edit-question" onKeyDown={onKeyDown}>
      <textarea
        ref={ref}
        aria-label="Edit your question"
        value={text}
        rows={3}
        onChange={(e) => setText(e.target.value)}
        className="w-full resize-y rounded-lg border border-input bg-background px-2.5 py-2 text-sm text-foreground outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
      />
      {showWarning ? (
        <p className="m-0 text-xs text-muted-foreground" role="note">
          {warning}
        </p>
      ) : null}
      <div className="flex items-center gap-2">
        <Button variant="primary" size="sm" disabled={trimmed === ""} onClick={() => onSend(trimmed)}>
          Send
        </Button>
        <Button variant="ghost" size="sm" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
