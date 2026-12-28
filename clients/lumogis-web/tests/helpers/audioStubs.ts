// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The browser audio APIs jsdom lacks, for the voice-mode tests that need them. Installed per
// test (not in tests/setup.ts), so every other test keeps jsdom's absence of them.
import { vi } from "vitest";

export interface AudioStubs {
  contexts: FakeAudioContext[];
  addModule: ReturnType<typeof vi.fn>;
  getUserMedia: ReturnType<typeof vi.fn>;
  tracks: FakeTrack[];
  /** Present only with `audioSession: true` (Safari). */
  audioSession: { type: string };
  nodes: FakeWorkletNode[];
  uninstall(): void;
}

export class FakeTrack {
  enabled = true;
  stopped = false;
  private listeners = new Map<string, Array<() => void>>();
  stop = vi.fn(() => {
    this.stopped = true;
  });
  addEventListener(type: string, fn: () => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]);
  }
  fire(type: string): void {
    (this.listeners.get(type) ?? []).forEach((f) => f());
  }
}

export class FakeWorkletNode {
  port = { onmessage: null as ((e: MessageEvent) => void) | null, close: vi.fn() };
  connect = vi.fn();
  disconnect = vi.fn();
  post(rms: number, n = 320, currentFrame = 0, sampleRate = 16000): void {
    this.port.onmessage?.({
      data: { rms, samples: new Float32Array(n).fill(rms), currentFrame, sampleRate },
    } as MessageEvent);
  }
}

export class FakeAudioContext {
  state: "running" | "suspended" | "closed" = "running";
  sampleRate = 16000;
  currentTime = 0;
  destination = {};
  onstatechange: (() => void) | null = null;
  resume = vi.fn(async () => undefined);
  close = vi.fn(async () => {
    this.state = "closed";
  });
  audioWorklet = { addModule: vi.fn(async () => undefined) };
  createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn() }));
  createGain = vi.fn(() => ({ gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() }));
  decodeAudioData = vi.fn(async () => ({ duration: 1 }) as AudioBuffer);
}

export function installAudioStubs(opts: { secure?: boolean; audioSession?: boolean } = {}): AudioStubs {
  const contexts: FakeAudioContext[] = [];
  const nodes: FakeWorkletNode[] = [];
  const tracks: FakeTrack[] = [];
  const addModule = vi.fn(async () => undefined);
  class Ctx extends FakeAudioContext {
    constructor() {
      super();
      this.audioWorklet = { addModule };
      contexts.push(this);
    }
  }
  class Node extends FakeWorkletNode {
    constructor() {
      super();
      nodes.push(this);
    }
  }
  const getUserMedia = vi.fn(async () => {
    const t = new FakeTrack();
    tracks.push(t);
    return { getTracks: () => [t], getAudioTracks: () => [t] } as unknown as MediaStream;
  });
  const audioSession = { type: "auto" };
  if (opts.audioSession) Object.defineProperty(navigator, "audioSession", { value: audioSession, configurable: true });
  const w = window as unknown as Record<string, unknown>;
  const prev = {
    AudioContext: w.AudioContext,
    AudioWorkletNode: w.AudioWorkletNode,
    isSecureContext: Object.getOwnPropertyDescriptor(window, "isSecureContext"),
    mediaDevices: Object.getOwnPropertyDescriptor(navigator, "mediaDevices"),
  };
  w.AudioContext = Ctx;
  w.AudioWorkletNode = Node;
  Object.defineProperty(window, "isSecureContext", { value: opts.secure ?? true, configurable: true });
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia }, configurable: true });
  return {
    contexts,
    addModule,
    getUserMedia,
    tracks,
    audioSession,
    nodes,
    uninstall() {
      if (opts.audioSession) Reflect.deleteProperty(navigator, "audioSession");
      w.AudioContext = prev.AudioContext;
      w.AudioWorkletNode = prev.AudioWorkletNode;
      if (prev.isSecureContext) Object.defineProperty(window, "isSecureContext", prev.isSecureContext);
      else Reflect.deleteProperty(window, "isSecureContext");
      if (prev.mediaDevices) Object.defineProperty(navigator, "mediaDevices", prev.mediaDevices);
      else Reflect.deleteProperty(navigator, "mediaDevices");
    },
  };
}
