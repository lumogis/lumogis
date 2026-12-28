// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";

import { encodeWav16k } from "@/features/voice/wav";

async function parse(blob: Blob) {
  const buf = await new Promise<ArrayBuffer>((resolve) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result as ArrayBuffer);
    r.readAsArrayBuffer(blob);
  });
  const dv = new DataView(buf);
  const tag = (o: number) => String.fromCharCode(...new Uint8Array(buf, o, 4));
  return {
    riff: tag(0),
    wave: tag(8),
    channels: dv.getUint16(22, true),
    rate: dv.getUint32(24, true),
    bits: dv.getUint16(34, true),
    dataLen: dv.getUint32(40, true),
    pcm: new Int16Array(buf.slice(44)),
  };
}

function sine(rate: number, seconds: number, amp = 0.5): Float32Array {
  const out = new Float32Array(Math.floor(rate * seconds));
  for (let i = 0; i < out.length; i += 1) out[i] = amp * Math.sin((2 * Math.PI * 440 * i) / rate);
  return out;
}

describe("encodeWav16k", () => {
  it("writes a 16 kHz mono 16-bit WAV from 48 kHz input", async () => {
    const blob = encodeWav16k(sine(48000, 1), 48000);
    expect(blob.type).toBe("audio/wav");
    const w = await parse(blob);
    expect([w.riff, w.wave, w.channels, w.rate, w.bits]).toEqual(["RIFF", "WAVE", 1, 16000, 16]);
    expect(w.dataLen).toBe(32000);
  });

  it("handles 44.1 kHz input (a ratio that is not whole)", async () => {
    const w = await parse(encodeWav16k(sine(44100, 1), 44100));
    expect(Math.abs(w.dataLen - 32000)).toBeLessThanOrEqual(2);
  });

  it("clamps values beyond ±1", async () => {
    const w = await parse(encodeWav16k(new Float32Array(48).fill(3), 48000));
    expect(Array.from(w.pcm)).toEqual([32767].concat(Array(w.pcm.length - 1).fill(32767)));
    const n = await parse(encodeWav16k(new Float32Array(48).fill(-3), 48000));
    expect(n.pcm[0]).toBe(-32768);
  });

  it("keeps the signal: a loud sine is still loud after down-sampling", async () => {
    const w = await parse(encodeWav16k(sine(48000, 0.5, 0.8), 48000));
    expect(Math.max(...Array.from(w.pcm))).toBeGreaterThan(20000);
  });
});
