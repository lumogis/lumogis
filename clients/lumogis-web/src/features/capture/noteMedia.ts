// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the editor accepts as a photo or a recording, before anything is stored (LUM-977 step 2b).
// The row stores the base MIME type (no parameters); the server's allowlist is JPEG, PNG and WebP
// for photos, and WebM, MP4/M4A, MP3 and WAV for audio.

import { MAX_SINGLE_AUDIO_BYTES, MAX_SINGLE_IMAGE_BYTES } from "../../pwa/captureOutbox";

export const IMAGE_ACCEPT = "image/jpeg,image/png,image/webp";
export const AUDIO_ACCEPT = "audio/*,audio/webm,video/webm";

export const AUDIO_TYPE_COPY = "This audio type can't be added. Use WebM, M4A, MP3 or WAV.";
export const IMAGE_TYPE_COPY = "This photo type can't be added. Use JPEG, PNG or WebP.";
export const IMAGE_TOO_LARGE_COPY = "This photo is too large (max 10 MB).";
export const AUDIO_TOO_LARGE_COPY = "This recording is too large (max 25 MB).";

const AUDIO_ALIASES: Record<string, string> = {
  "audio/x-m4a": "audio/mp4",
  "audio/m4a": "audio/mp4",
  "audio/x-wav": "audio/wav",
  "audio/wave": "audio/wav",
  "audio/x-mpeg": "audio/mpeg",
  "audio/mp3": "audio/mpeg",
  "video/webm": "audio/webm",
};
const AUDIO_ALLOWED = new Set(["audio/webm", "audio/mp4", "audio/mpeg", "audio/wav"]);
const IMAGE_ALLOWED = new Set(["image/jpeg", "image/png", "image/webp"]);

/** `audio/webm;codecs=opus` -> `audio/webm`; M4A and WAV aliases folded; `null` when not accepted. */
export function normalizeAudioMime(type: string): string | null {
  const base = (type.split(";", 1)[0] ?? "").trim().toLowerCase();
  const mapped = AUDIO_ALIASES[base] ?? base;
  return AUDIO_ALLOWED.has(mapped) ? mapped : null;
}

/** The refusal copy for a picked photo, or `null` when it can be stored. */
export function imageRefusal(file: Blob): string | null {
  const base = (file.type.split(";", 1)[0] ?? "").trim().toLowerCase();
  if (!IMAGE_ALLOWED.has(base)) return IMAGE_TYPE_COPY;
  if (file.size > MAX_SINGLE_IMAGE_BYTES) return IMAGE_TOO_LARGE_COPY;
  return null;
}

export function audioRefusal(file: Blob): string | null {
  if (!normalizeAudioMime(file.type)) return AUDIO_TYPE_COPY;
  if (file.size > MAX_SINGLE_AUDIO_BYTES) return AUDIO_TOO_LARGE_COPY;
  return null;
}

/** A file name for a download or an upload part, from the MIME. */
export function extensionFor(mime: string): string {
  switch (mime) {
    case "image/jpeg":
      return "jpg";
    case "image/png":
      return "png";
    case "image/webp":
      return "webp";
    case "audio/webm":
      return "webm";
    case "audio/mp4":
      return "m4a";
    case "audio/mpeg":
      return "mp3";
    case "audio/wav":
      return "wav";
    default:
      return "bin";
  }
}
