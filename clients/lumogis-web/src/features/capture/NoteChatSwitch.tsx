// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// **Use in chat** (LUM-977 step 2b): on by default. The change goes through the note engine (a
// field like the words: written to the row at once and sent at once), so the engine's `base`
// always knows what the server holds and a note kept out of chat never enters chat.

import { Switch } from "../../components/ui/switch";

export function NoteChatSwitch({
  inChat,
  recallState,
  onChange,
  disabled,
}: {
  inChat: boolean;
  recallState: "current" | "catching_up";
  onChange: (on: boolean) => void;
  disabled?: boolean;
}): JSX.Element {
  const helper = !inChat
    ? "Chat won't use this note. Turning this off also removes it for anyone you shared it with."
    : recallState === "catching_up"
      ? "Not in chat yet. Lumogis adds it as soon as it can."
      : "Chat can use this note.";
  return (
    <div className="flex items-start justify-between gap-3 py-2" data-testid="note-chat-switch">
      <div className="min-w-0">
        <span className="text-sm font-medium">Use in chat</span>
        <p className="m-0 text-xs text-muted-foreground" data-testid="note-chat-helper">
          {helper}
        </p>
      </div>
      <Switch aria-label="Use in chat" checked={inChat} disabled={disabled} onCheckedChange={(v) => onChange(v)} />
    </div>
  );
}
