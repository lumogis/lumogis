// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — the sentences shared by the offer after a move and Recently sorted.

export const count = (n: number, word: string) => `${n} ${n === 1 ? word : `${word}s`}`;

export const mails = (n: number) => count(n, "mail");

export const keptSentence = (kept: number) =>
  kept === 1
    ? "1 mail was moved again since and stays where it is."
    : `${kept} mails were moved again since and stay where they are.`;

export const futureMailSentence = (from: string, place: string) =>
  `Future mail from ${from} goes to ${place}.`;
