// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-56 — what an admin agrees to when turning on web search. Kept out of help.ts: every
// value there is held to 30 words and 2 sentences (tests/design/helpCopy.test.ts). This one is
// checked by tests/design/disclosures.test.ts instead: at most 60 words and 3 sentences, and
// the engines it names must be exactly the ones in config/searxng/settings.yml.

export const WEB_SEARCH_TURN_ON_DISCLOSURE =
  "When a member turns on Search the web in a chat, a few words written from the message they send are sent to Brave and Mojeek from this home's internet address. Documents, chats and answers are never sent. Members can search only while the privacy level allows online lookups.";
