// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the editor says about the page behind a link saved in a note (LUM-1102): the only place
// these sentences are written. The keys are the server's reasons (`LinkReason`); the server's
// `test_reason_vocabulary_parity` keeps them equal to the database and the API.

import type { CaptureLinkSummary } from "../../api/captures";

export const LINK_MARK = "Couldn't read this page";
export const LINK_READING = "Reading the page…";
export const LINK_WHY = "Why?";
export const LINK_READ_BUTTON = "Read the page";
export const NOTHING_TO_READ = "There is nothing to read again for this page.";
/** The card's quiet mark: no link of the note was read and one failed. */
export const CARD_LINK_MARK = "Page not read";

export type LinkReason = NonNullable<CaptureLinkSummary["reason"]>;

export const REASON_SENTENCES: Record<LinkReason, string> = {
  privacy_level:
    "Your privacy level keeps Lumogis from reading web pages. You can change it in Settings → Privacy.",
  private_link: "This looks like a private or one-time link, so Lumogis didn't open it.",
  refused: "Lumogis reads pages on the public internet only.",
  unreachable: "The site didn't answer.",
  too_large: "The page is too large to read.",
  not_a_page: "This link isn't a web page.",
  bot_challenge: "The site asked for a check only a person can pass.",
  login_wall: "The page needs you to sign in.",
  cookie_wall: "The page showed only a cookie notice.",
  error_page: "The site showed an error page.",
  needs_javascript: "The page needs a browser to show its words.",
  too_little_text: "Lumogis found too few words on this page to read.",
  busy: "Lumogis read many pages just now. Try again in a few minutes.",
  failed: "Lumogis couldn't finish reading this page. Try again.",
};

export function reasonSentence(reason: LinkReason | null | undefined): string {
  return (reason && REASON_SENTENCES[reason]) || REASON_SENTENCES.failed;
}
