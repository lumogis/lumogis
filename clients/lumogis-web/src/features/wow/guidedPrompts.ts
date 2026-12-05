// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The suggestion chips that need documents (LUM-216). Kept apart from the card component so
// WowGate and its tests can import them (LUM-1009).

export const GUIDED_PROMPTS = [
  "What deadlines or commitments appear across my documents?",
  "Which people or organisations show up in more than one place, and how are they connected?",
  "Summarise recurring themes across everything Lumogis has ingested so far.",
  "What should I follow up on based on notes and files Lumogis knows about?",
] as const;
