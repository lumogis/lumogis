// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — starter questions that need no documents. An empty chat shows these when the
// library is empty or Lumogis has not found anything in it yet (the guided prompts need
// entities). Each is a request any assistant can answer, short enough to answer quickly on
// a small local model; none mentions documents, files or the library.

export const GENERAL_STARTERS = [
  "Plan five easy dinners for this week.",
  "Explain how a mortgage works in simple words.",
  "Help me write a polite note to a neighbour.",
] as const;
