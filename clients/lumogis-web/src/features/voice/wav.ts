// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — PCM → 16 kHz mono 16-bit WAV for `POST /api/v1/voice/transcribe`.
//
// The down-sample is a box average: some aliasing, which Whisper tolerates. A 16 kHz
// AudioContext is NOT used instead: the one context also plays the 24 kHz home voice,
// which would lose its top band.

export const WAV_RATE = 16000;

/** Float32 mono samples at `inputRate` → a `audio/wav` Blob at 16 kHz, 16-bit. */
export function encodeWav16k(samples: Float32Array, inputRate: number): Blob {
  const outLen = Math.max(0, Math.floor((samples.length * WAV_RATE) / inputRate));
  const pcm = new Int16Array(outLen);
  const ratio = inputRate / WAV_RATE;
  for (let i = 0; i < outLen; i += 1) {
    const from = Math.floor(i * ratio);
    const to = Math.min(samples.length, Math.max(from + 1, Math.floor((i + 1) * ratio)));
    let sum = 0;
    for (let j = from; j < to; j += 1) sum += samples[j] ?? 0;
    const v = Math.max(-1, Math.min(1, sum / (to - from)));
    pcm[i] = v < 0 ? Math.round(v * 0x8000) : Math.round(v * 0x7fff);
  }
  const dataBytes = pcm.length * 2;
  const buf = new ArrayBuffer(44 + dataBytes);
  const dv = new DataView(buf);
  const ascii = (off: number, s: string): void => {
    for (let i = 0; i < s.length; i += 1) dv.setUint8(off + i, s.charCodeAt(i));
  };
  ascii(0, "RIFF");
  dv.setUint32(4, 36 + dataBytes, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  dv.setUint32(16, 16, true);
  dv.setUint16(20, 1, true); // PCM
  dv.setUint16(22, 1, true); // mono
  dv.setUint32(24, WAV_RATE, true);
  dv.setUint32(28, WAV_RATE * 2, true);
  dv.setUint16(32, 2, true);
  dv.setUint16(34, 16, true);
  ascii(36, "data");
  dv.setUint32(40, dataBytes, true);
  new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: "audio/wav" });
}
