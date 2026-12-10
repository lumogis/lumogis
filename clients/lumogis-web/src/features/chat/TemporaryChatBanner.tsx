// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What a temporary chat is, said above the thread (LUM-1014). It names what stays true:
// documents, memory and personal instructions can still be used to answer, an online model's
// provider receives the messages, and actions still ask first.

export const TEMPORARY_CHAT_TITLE = "Temporary chat";
export const TEMPORARY_CHAT_BODY =
  "Lumogis does not save this chat, list it or learn from it. It is gone when you leave, close or reload this page. Lumogis can still use your documents, memory and personal instructions to answer, an online model's provider receives the messages as usual, and actions still ask first (or run, in Do mode) as usual.";
export const TEMPORARY_ATTACH_OFF = "Attachments are off in a temporary chat, because attached files are kept in your Library.";
export const TEMPORARY_LEAVE_TITLE = "Leave this temporary chat?";
export const TEMPORARY_LEAVE_DESCRIPTION = "It is not saved and will be gone.";

export function TemporaryChatBanner() {
  return (
    <section
      aria-label="Temporary chat"
      data-testid="temporary-chat-banner"
      className="mx-auto mb-3 w-full max-w-(--lumogis-page-w) rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm"
    >
      <p className="m-0 font-medium text-foreground">{TEMPORARY_CHAT_TITLE}</p>
      <p className="m-0 mt-0.5 text-muted-foreground">{TEMPORARY_CHAT_BODY}</p>
      <p className="m-0 mt-0.5 text-xs text-muted-foreground">{TEMPORARY_ATTACH_OFF}</p>
    </section>
  );
}
