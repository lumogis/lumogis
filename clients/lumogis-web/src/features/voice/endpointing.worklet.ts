// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — runs in the AudioWorklet thread: cuts the microphone into 20 ms mono frames and
// posts each one (rms + samples, transferred) to the page. No decisions here; the page's
// endpointer decides. Loaded as a same-origin file (`?worker&url`), so the CSP's
// `script-src 'self'` covers it.
//
// The project's `lib` is DOM only: these three globals exist in the worklet scope but not in
// the DOM typings, so they are declared here instead of adding a `@types` package.

declare const sampleRate: number;
declare const currentFrame: number;
declare abstract class AudioWorkletProcessor {
  readonly port: MessagePort;
  constructor();
  abstract process(inputs: Float32Array[][], outputs: Float32Array[][]): boolean;
}
declare function registerProcessor(name: string, ctor: new () => AudioWorkletProcessor): void;

const FRAME_MS = 20;

class EndpointingProcessor extends AudioWorkletProcessor {
  private readonly size = Math.max(1, Math.round((sampleRate * FRAME_MS) / 1000));
  private buf = new Float32Array(this.size);
  private fill = 0;

  process(inputs: Float32Array[][]): boolean {
    const ch = inputs[0]?.[0];
    if (ch === undefined) return true;
    let i = 0;
    while (i < ch.length) {
      const n = Math.min(this.size - this.fill, ch.length - i);
      this.buf.set(ch.subarray(i, i + n), this.fill);
      this.fill += n;
      i += n;
      if (this.fill === this.size) {
        let sum = 0;
        for (let k = 0; k < this.size; k += 1) {
          const v = this.buf[k] ?? 0;
          sum += v * v;
        }
        const samples = this.buf;
        this.port.postMessage({ rms: Math.sqrt(sum / this.size), samples, currentFrame }, [samples.buffer]);
        this.buf = new Float32Array(this.size);
        this.fill = 0;
      }
    }
    return true;
  }
}

registerProcessor("lumogis-endpointing", EndpointingProcessor);
