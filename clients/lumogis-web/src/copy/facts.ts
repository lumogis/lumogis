// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Words for What Lumogis knows about you (LUM-1222), shared by the page, the chat and the
// empty chat page.

export const FACTS_PATH = "/settings/facts";
export const FACTS_PAGE_TITLE = "What Lumogis knows about you";

export const SHARE_SENTENCE =
  "Everyone in the household can see it, and their chats can use it, also with an online model if they use one.";
export const CHAT_STAYS = "The chat where you said it stays, and so does a chat summary you shared.";
export const NOT_USED_BEFORE = "Saved, but it isn't used yet: \"Use this in my chats\" is switched off under ";
export const SWITCHED_OFF = "\"Use this in my chats\" is switched off, so About you and these facts aren't used.";
export const USE_LABEL = "Use this in my chats";
export const NOTICE_LABEL = "Offer me things noticed in my chats";
export const NOTICE_NOTE = "Lumogis reads your own new messages, on this computer. Nothing is saved until you say yes.";
export const CANNOT_NOTICE =
  "Lumogis can't notice things with the AI model on this computer. \"Remember that …\" still works.";

export const ADD_FAILED = "Lumogis couldn't save that. Nothing was saved.";
export const CHANGE_FAILED = "Lumogis couldn't change that. Nothing was changed.";
export const DELETE_FAILED = "Lumogis couldn't delete that. Nothing was deleted.";
export const tooManyFacts = (limit: number): string =>
  `You have ${limit} facts, which is the most Lumogis keeps. Delete one first.`;

export const noticedLine = (n: number): string => `Lumogis noticed ${n} ${n === 1 ? "thing" : "things"} about you.`;
export const NOTICED_LINK = "Have a look";

export const USED_MINE = "From what you told Lumogis:";
export const usedShared = (name: string): string => `From what ${name} shared:`;
export const SOMEONE = "another member";
