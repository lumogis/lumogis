// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure helpers for "Read aloud" (LUM-1047): which voice, how to cut the text, which text.
// Only voices the browser reports as on-device (`localService === true`) are ever used, so
// an answer never goes to a voice the browser declares remote. The flag is browser-reported
// (Chrome and Edge set it for their cloud voices today); a stubbed remote voice in the e2e
// guards the selection. The voice follows the DEVICE language, not the answer's language.

/** A local voice: the device language first, then the default, then the first local one. */
export function pickLocalVoice(voices: readonly SpeechSynthesisVoice[], lang: string): SpeechSynthesisVoice | null {
  const local = voices.filter((v) => v.localService === true);
  if (local.length === 0) return null;
  const primary = lang.split("-")[0]?.toLowerCase() ?? "";
  const sameLanguage = local.find((v) => v.lang.split(/[-_]/)[0]?.toLowerCase() === primary);
  return sameLanguage ?? local.find((v) => v.default) ?? local[0] ?? null;
}

/** Sentence-sized pieces of at most `max` characters (speech engines drop long utterances). */
export function chunkForSpeech(text: string, max = 200): string[] {
  const pieces = text
    .split(/\n+|(?<=[.!?…])\s+/)
    .map((p) => p.trim())
    .filter((p) => p.length > 0);
  const out: string[] = [];
  let current = "";
  const flush = (): void => {
    if (current !== "") out.push(current);
    current = "";
  };
  for (let piece of pieces) {
    while (piece.length > max) {
      let cut = piece.lastIndexOf(" ", max);
      if (cut <= 0) cut = max;
      flush();
      out.push(piece.slice(0, cut).trim());
      piece = piece.slice(cut).trim();
    }
    if (piece === "") continue;
    if (current !== "" && current.length + 1 + piece.length > max) flush();
    current = current === "" ? piece : `${current} ${piece}`;
  }
  flush();
  return out;
}

/** The answer's text for speech: code blocks become "Code block.", controls are dropped. */
export function speechTextFrom(el: HTMLElement): string {
  const clone = el.cloneNode(true) as HTMLElement;
  clone.querySelectorAll("pre").forEach((pre) => pre.replaceWith(document.createTextNode("Code block.")));
  clone.querySelectorAll("button, svg, [aria-hidden='true']").forEach((n) => n.remove());
  clone.querySelectorAll("p, li, h1, h2, h3, h4, h5, h6, tr, blockquote").forEach((n) => {
    n.append(document.createTextNode("\n"));
  });
  return (clone.textContent ?? "")
    .split("\n")
    .map((l) => l.replace(/\s+/g, " ").trim())
    .filter((l) => l !== "")
    .join("\n");
}
