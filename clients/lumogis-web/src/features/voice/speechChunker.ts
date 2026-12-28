// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — cuts a streamed answer into sentences to speak. Each finished sentence goes
// through `stripMarkdown` and then `chunkForSpeech` (the length limit Read aloud uses). The
// first piece of an answer is cut short, so that the voice starts sooner; the pieces after it
// grow only as fast as the sound already lined up allows, so that the voice does not stop.

import { chunkForSpeech } from "@/features/chat/readAloud";
import { stripMarkdown } from "@/features/chat/markdownTokens";

export const MIN_SENTENCE_CHARS = 15;
export const FIRST_PIECE_CHARS = 40;
// Measured with the voice on a home computer's processor (December 2026), in seconds: the sound
// of a piece, and the time to make it with 1.8 times in reserve (the chat model is writing).
const SOUND_S = 0.2;
const SOUND_S_PER_CHAR = 0.055;
const MAKE_S = 0.65;
const MAKE_S_PER_CHAR = 0.036;
// Without a mark, a break before one of these (or a run of them, "so that") sounds more natural
// than one inside a phrase.
const PHRASE_START =
  /\s(?:(?:and|or|but|because|so|that|which|who|where|when|while|if|until|then|before|after|for|with|without|from|into|about|to|in|on|at|by)\s)+/gi;
// Markdown signs or an address: a cut after one could have half a marker read aloud.
const NO_CUT_SIGNS = /[*_~[\]|#<>`]|:\/\//;
/** Never cut after one of these (compared lower-case, without the final dot). */
export const NO_CUT_ABBREVIATIONS: readonly string[] = [
  "dr",
  "mr",
  "mrs",
  "ms",
  "st",
  "no",
  "vs",
  "etc",
  "e.g",
  "i.e",
];
const FENCE = "```";
const CODE_BLOCK = "Code block.";

export interface SpeechChunker {
  push(delta: string): string[];
  flush(): string[];
}

function blocksCut(before: string): boolean {
  // A numbered list item ("1. Peas"): the number that starts the line.
  if (/^\s*\d+$/.test(before)) return true;
  const word = /([A-Za-z][A-Za-z.]*)$/.exec(before)?.[1] ?? "";
  if (/^[A-Z]$/.test(word)) return true; // an initial: "J. Smith"
  return NO_CUT_ABBREVIATIONS.includes(word.toLowerCase());
}

/** The index just after the first finished sentence in `buf`, or -1 when none yet. */
function sentenceEnd(buf: string): { end: number; skip: number } | null {
  for (let i = 0; i < buf.length; i += 1) {
    const ch = buf[i] as string;
    if (ch === "\n") return { end: i, skip: i + 1 };
    if (ch === "?" || ch === "!" || ch === "…" || ch === ".") {
      const next = buf[i + 1];
      if (next === undefined) return null; // cannot tell yet
      if (!/\s/.test(next)) continue;
      if (ch === "." && blocksCut(buf.slice(0, i))) continue;
      return { end: i + 1, skip: i + 1 };
    }
  }
  return null;
}

const plain = (raw: string): string => stripMarkdown(raw).replace(/https?:\/\/\S+/g, "link");

// At the start of the rest, a sign from inside the sentence ("1250 - 300") would be read as a
// list or heading marker and dropped.
const READS_AS_MARKER = /^(>|([-+*]|#{1,6}|\d+[.)])\s)/;

/**
 * Where to cut a piece of at most `limit` characters off `s`, or null. `lead` is the length of
 * the held words that will be spoken before it. Both the piece and the rest are long enough to
 * be spoken alone. The first piece ends at the first mark, to be heard soon; a later one takes
 * as much as it may, and only from a sentence that is too long for it.
 */
function pieceEnd(s: string, lead: number, limit: number, first: boolean): number | null {
  const fits = (e: number): boolean => lead + e >= MIN_SENTENCE_CHARS && lead + e <= limit;
  const long = lead + s.length >= limit + MIN_SENTENCE_CHARS;
  if (!first && !long) return null;
  const marks = [...s.matchAll(/[,;:](?=\s)/g)].map((m) => m.index + 1).filter(fits);
  let end = first ? marks[0] : marks[marks.length - 1];
  if (end === undefined && long) {
    const space = s.lastIndexOf(" ", limit - lead);
    if (fits(space)) end = space;
    if (!first) {
      const phrases = [...s.matchAll(PHRASE_START)].map((m) => m.index);
      end = phrases.filter((e) => fits(e) && lead + e >= limit / 2).pop() ?? end;
    }
  }
  if (end === undefined || NO_CUT_SIGNS.test(s.slice(0, end))) return null;
  const rest = s.slice(end).trimStart();
  if (READS_AS_MARKER.test(rest)) return null;
  return plain(rest).trim().length >= MIN_SENTENCE_CHARS ? end : null;
}

/** `growing`: cut later pieces too (a voice that has to make each piece before it can play it). */
export function createSpeechChunker(max = 200, growing = true): SpeechChunker {
  let buf = "";
  let inFence = false;
  let held = "";
  // Of this answer: seconds of sound emitted, and seconds it takes to make all but the first
  // piece (that one is made before anything plays).
  let sound = 0;
  let made = 0;

  const say = (out: string[], pieces: string[]): void => {
    for (const piece of pieces) {
      if (sound > 0) made += MAKE_S + MAKE_S_PER_CHAR * piece.length;
      sound += SOUND_S + SOUND_S_PER_CHAR * piece.length;
      out.push(piece);
    }
  };

  /** The longest next piece that is made before the sound lined up has played. */
  const nextLimit = (): number => {
    const inTime = Math.floor((sound - made - MAKE_S) / MAKE_S_PER_CHAR);
    return Math.min(max, Math.max(FIRST_PIECE_CHARS, inTime));
  };

  const speakable = (raw: string): string[] => {
    const text = plain(raw);
    if (text === "") return [];
    const joined = held === "" ? text : `${held} ${text}`;
    if (joined.length < MIN_SENTENCE_CHARS) {
      held = joined;
      return [];
    }
    held = "";
    return chunkForSpeech(joined, max);
  };

  const drain = (final: boolean): string[] => {
    const out: string[] = [];
    for (;;) {
      if (inFence) {
        const close = buf.indexOf(FENCE);
        if (close < 0) break;
        buf = buf.slice(close + FENCE.length);
        inFence = false;
        say(out, chunkForSpeech(CODE_BLOCK, max));
        continue;
      }
      const open = buf.indexOf(FENCE);
      const text = open < 0 ? buf : buf.slice(0, open);
      const cut = sentenceEnd(text);
      const first = sound === 0;
      const limit = first ? FIRST_PIECE_CHARS : nextLimit();
      if (first || (growing && limit < max)) {
        // A finished sentence, else what has arrived of the unfinished one.
        const s = cut === null ? text : text.slice(0, cut.end);
        const skip = s.length - s.trimStart().length;
        const end = pieceEnd(s.slice(skip), held === "" ? 0 : held.length + 1, limit, first);
        if (end !== null) {
          say(out, speakable(s.slice(skip, skip + end)));
          buf = buf.slice(skip + end);
          continue;
        }
      }
      if (cut !== null) {
        say(out, speakable(buf.slice(0, cut.end)));
        buf = buf.slice(cut.skip);
        continue;
      }
      if (open >= 0) {
        say(out, speakable(buf.slice(0, open)));
        buf = buf.slice(open + FENCE.length);
        inFence = true;
        continue;
      }
      break;
    }
    if (final) {
      if (inFence) say(out, chunkForSpeech(CODE_BLOCK, max));
      else if (buf.trim() !== "") say(out, speakable(buf));
      if (held !== "") say(out, chunkForSpeech(held, max));
      buf = "";
      held = "";
      inFence = false;
    }
    return out;
  };

  return {
    push(delta) {
      buf += delta;
      return drain(false);
    },
    flush() {
      return drain(true);
    },
  };
}
