// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — which transcripts become a question. Pure. The speech engine has no no-speech
// probability to offer (`TranscriptionSegment` is start/end/text), so the guard judges
// text and energy only.

export const MIN_VOICED_MS = 250;
export const ECHO_OVERLAP = 0.7;
export const ECHO_WINDOW_MS = 3000;

/**
 * What Whisper-class models are known to "hear" in noise or silence. Short, lower-case,
 * punctuation removed; matched only for transcripts of at most three words.
 */
export const PHANTOM_TRANSCRIPTS: readonly string[] = [
  "thank you",
  "thanks",
  "thank you for watching",
  "thanks for watching",
  "you",
  "bye",
  "okay",
  "oh",
  "uh",
  "um",
  "hmm",
  "so",
  "please subscribe",
  "subtitles by",
  "",
];

export type GuardVerdict = "send" | "noise" | "echo";

export function normalise(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, "")
    .replace(/\s+/g, " ")
    .trim();
}

export function shouldSend(input: {
  text: string;
  voicedMs: number;
  /** The utterance began as a barge-in, or started within `ECHO_WINDOW_MS` of playback end. */
  nearPlayback: boolean;
  /** The sentences played in the last 10 s. */
  recentSpoken: readonly string[];
}): GuardVerdict {
  const norm = normalise(input.text);
  if (norm === "" || input.voicedMs < MIN_VOICED_MS) return "noise";
  const words = norm.split(" ");
  if (words.length <= 3 && PHANTOM_TRANSCRIPTS.includes(norm)) return "noise";
  if (input.nearPlayback && input.recentSpoken.length > 0) {
    const spoken = new Set(normalise(input.recentSpoken.join(" ")).split(" "));
    const hits = words.filter((w) => spoken.has(w)).length;
    if (hits / words.length >= ECHO_OVERLAP) return "echo";
  }
  return "send";
}
