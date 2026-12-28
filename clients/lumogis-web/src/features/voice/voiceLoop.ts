// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the voice-mode loop: listen, transcribe, send as an ordinary chat turn, speak
// the answer sentence by sentence, listen again. A plain class: React-free, all I/O injected,
// so the whole state machine is tested with fakes and a fake clock.
//
// The event × state table lives in the plan; every cell not handled here cannot happen
// because the input is switched off in that state (the endpointer is "paused", the track
// disabled, or the control not rendered).

import { MIC_REFUSED_MSG } from "@/hooks/useAudioRecorder";
import { MIN_DELTA, MIN_INTERVAL_MS } from "@/hooks/useAudioLevel";
import { dictationErrorMessage } from "@/api/voice";
import {
  VOICE_MIC_PAUSED,
  VOICE_RUNAWAY,
  VOICE_SEND_FAILED_COPY,
  VOICE_TAP_NOTICE,
} from "@/copy/voice";

import { createEndpointer, type EndpointEvent, type EndpointFrame } from "./endpointer";
import { createSpeechChunker } from "./speechChunker";
import type { QueueMode, SpeechQueue } from "./speechQueue";
import { ECHO_WINDOW_MS, shouldSend } from "./transcriptGuard";
import { HANDOVER_DEAF_MS, type BargeIn } from "./voicePlatform";
import { encodeWav16k } from "./wav";

export type VoiceState =
  | "off"
  | "starting"
  | "listening"
  | "transcribing"
  | "thinking"
  | "speaking"
  | "error";

/**
 * What the chat page gives a voice send. A voice send never passes `replace` or
 * `userMessageId`, so the 409 wait-and-retry and the unsent-turn retry cannot re-enter
 * `sendTurn` with the same sink: `onEnd` is called exactly once per send.
 */
export interface VoiceTurnSink {
  signal: AbortSignal;
  onDelta(delta: string): void;
  /** `code`: the Core error literal when there is one (e.g. `stale_history`). */
  onEnd(outcome: "complete" | "stopped" | "error", copy?: string, code?: string): void;
}

export interface VoiceFrame extends EndpointFrame {
  /** The worklet's `currentFrame` at posting time (dropped-frame accounting). */
  currentFrame?: number;
}

/** Thrown by a capture whose reason has its own words (e.g. the worklet did not load). */
export class VoiceUnavailableError extends Error {
  constructor(readonly copy: string) {
    super(copy);
  }
}

export interface VoiceCapture {
  /** Called inside the tap handler's call stack: resumes the audio context, then asks for the mic. */
  open(handlers: {
    onFrame(frame: VoiceFrame): void;
    /** The microphone or the audio context is gone (another app took it, the browser paused it). */
    onEnded(): void;
    /** A releasing capture closed (false) or reopened (true) the microphone. */
    onMic(live: boolean): void;
  }): Promise<void>;
  /**
   * `setTrackEnabled(false)` closes the microphone and `setTrackEnabled(true)` opens it again,
   * which takes up to about a second.
   */
  readonly releasesMic: boolean;
  setTrackEnabled(enabled: boolean): void;
  close(): void;
}

export interface VoiceLoopDeps {
  capture: VoiceCapture;
  transcribe(wav: Blob, signal: AbortSignal): Promise<string>;
  send(text: string, sink: VoiceTurnSink, opts: { afterStop: boolean }): Promise<void>;
  /** The chat page's own Stop (`cancelStream`). */
  stopAnswer(): void;
  queue: SpeechQueue;
  bargeIn: BargeIn;
  now?: () => number;
}

export interface VoiceSnapshot {
  state: VoiceState;
  /** 0–1, from the worklet's frame rms. */
  level: number;
  /** The last thing heard. */
  transcript: string;
  /** The answer so far. */
  answerText: string;
  error: string | null;
  /** A line for the sheet that is not an error state (offline, the tap notice…). */
  notice: string | null;
  /** The error ended the session: no Try again. */
  fatal: boolean;
  /** The member is talking right now. */
  heard: boolean;
  mode: QueueMode;
  bargeIn: BargeIn;
  /** While listening: false until words are really heard (the microphone may be reopening). */
  micReady: boolean;
  debug: { droppedFrames: number };
}

const QUICK_MS = 1500;
const RUNAWAY_TURNS = 6;
const RECENT_SPOKEN_MS = 10_000;
const LEVEL_GAIN = 8;

interface Spoken {
  text: string;
  /** null while the turn is still playing. */
  endedAt: number | null;
}

export class VoiceLoop {
  private readonly d: VoiceLoopDeps;
  private readonly now: () => number;
  private readonly ep = createEndpointer();
  private chunker = createSpeechChunker();
  private readonly listeners = new Set<() => void>();
  private snap: VoiceSnapshot;

  private state: VoiceState = "off";
  private session = 0;
  private turn = 0;
  private turnOpen = false;
  private turnCtrl: AbortController | null = null;
  private awaitingEnd: number | null = null;
  private pendingSend: string | null = null;
  private lastInterrupted = false;
  private transcribeCtrl: AbortController | null = null;
  private utterGen = 0;

  private bargeIn: BargeIn;
  private bargeFlag = false;
  private deafMs = HANDOVER_DEAF_MS;
  private deafDoubled = false;
  private deafTimer: ReturnType<typeof setTimeout> | null = null;

  private echoDrops = 0;
  private quickTurns = 0;
  private playbackEndedAt = 0;
  private playStartedAt = 0;
  private playedThisTurn = false;
  private spoken: Spoken[] = [];

  private level = 0;
  private lastLevelAt = -Infinity;
  private lastCurrentFrame: number | null = null;
  private droppedFrames = 0;
  private transcript = "";
  private answerText = "";
  private error: string | null = null;
  private notice: string | null = null;
  private fatal = false;
  private heard = false;
  private micLive = true;

  constructor(deps: VoiceLoopDeps) {
    this.d = deps;
    this.now = deps.now ?? (() => Date.now());
    this.bargeIn = deps.bargeIn;
    deps.queue.onIdle(() => this.onQueueIdle());
    deps.queue.onPlaying(() => this.onQueuePlaying());
    this.snap = this.build();
  }

  // ── external surface ────────────────────────────────────────────────────

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): VoiceSnapshot => this.snap;

  /** Must run inside the tap handler (the capture resumes the audio context there). */
  open(): Promise<void> {
    if (this.state !== "off") return Promise.resolve();
    const session = ++this.session;
    this.resetSession();
    this.state = "starting";
    this.emit();
    return this.d.capture
      .open({
        onFrame: (f) => this.onFrame(f, session),
        onEnded: () => {
          if (session === this.session) this.closeWithError(VOICE_MIC_PAUSED);
        },
        onMic: (live) => {
          if (session !== this.session) return;
          this.micLive = live;
          if (live) this.lastCurrentFrame = null; // the gap is not dropped frames
          this.emit();
        },
      })
      .then(
        () => {
          // Closed while the microphone was being granted: close() already stopped it.
          if (session !== this.session || this.state !== "starting") return;
          this.ep.reset();
          this.goListening(false);
        },
        (err: unknown) => {
          if (session !== this.session) return;
          this.state = "error";
          this.fatal = true;
          this.error = err instanceof VoiceUnavailableError ? err.copy : MIC_REFUSED_MSG;
          this.ep.setMode("paused");
          this.emit();
        },
      );
  }

  /** End, the sheet dismissed, page hidden, unmount, chat switched. Never stops the answer. */
  close(): void {
    if (this.state === "off") return;
    this.teardown();
    this.state = "off";
    this.emit();
  }

  /** The circle / Interrupt button. */
  interrupt(): void {
    if (this.state === "transcribing") {
      this.utterGen += 1;
      this.transcribeCtrl?.abort();
      this.goListening(false);
    } else if (this.state === "thinking" || this.state === "speaking") {
      this.interruptAnswer("tap");
    }
  }

  tryAgain(): void {
    if (this.state === "error" && !this.fatal) {
      this.error = null;
      this.goListening(false);
    }
  }

  // ── frames and endpointer events ────────────────────────────────────────

  private onFrame(f: VoiceFrame, session: number): void {
    if (session !== this.session || this.state === "off" || this.state === "starting") return;
    if (f.currentFrame !== undefined) {
      if (this.lastCurrentFrame !== null && f.samples.length > 0) {
        const missed = Math.round((f.currentFrame - this.lastCurrentFrame) / f.samples.length) - 1;
        if (missed > 0) {
          this.droppedFrames += missed;
          this.emit(); // rare; Chunk P-2 reads the number
        }
      }
      this.lastCurrentFrame = f.currentFrame;
    }
    const t = this.now();
    const lv = Math.min(1, f.rms * LEVEL_GAIN);
    if (t - this.lastLevelAt >= MIN_INTERVAL_MS && Math.abs(lv - this.level) >= MIN_DELTA) {
      this.level = lv;
      this.lastLevelAt = t;
      this.emit();
    }
    const ev = this.ep.push(f);
    if (ev !== null) this.onEndpoint(ev);
  }

  private onEndpoint(ev: EndpointEvent): void {
    if (ev.type === "speech-start") {
      this.heard = true;
      this.notice = null;
      this.emit();
    } else if (ev.type === "barge-in") {
      this.heard = true;
      this.bargeFlag = true;
      this.interruptAnswer("barge");
    } else if (ev.type === "speech-dropped") {
      // Too short to be a question: clear the ring and the barge-in mark, send nothing.
      this.heard = false;
      this.bargeFlag = false;
      this.emit();
    } else {
      this.heard = false;
      this.onUtterance(ev);
    }
  }

  private onUtterance(ev: Extract<EndpointEvent, { type: "speech-end" }>): void {
    if (this.state !== "listening" && this.state !== "thinking" && this.state !== "speaking") return;
    const durMs = (ev.samples.length / ev.sampleRate) * 1000;
    // NOTE: `durMs` includes the pre-roll and the trailing END_MS of quiet, so `startedAt` is
    // about 1.2 s early and the near-playback / quick checks are that much more generous. It errs
    // toward treating speech as echo (safe); subtract END_MS here if Chunk P shows real follow-ups
    // dropped as echo.
    const startedAt = this.now() - durMs;
    const fromBarge = this.bargeFlag;
    const nearPlayback =
      fromBarge ||
      (this.playbackEndedAt > 0 && startedAt - this.playbackEndedAt <= ECHO_WINDOW_MS);
    const startedNearEnd =
      this.playbackEndedAt > 0 && startedAt - this.playbackEndedAt <= QUICK_MS;
    this.bargeFlag = false;
    this.state = "transcribing";
    this.ep.setMode("paused");
    this.emit();
    const ctrl = new AbortController();
    this.transcribeCtrl = ctrl;
    const gen = ++this.utterGen;
    const wav = encodeWav16k(ev.samples, ev.sampleRate);
    void this.d.transcribe(wav, ctrl.signal).then(
      (text) => {
        if (gen !== this.utterGen || this.state !== "transcribing") return;
        const verdict = shouldSend({
          text,
          voicedMs: ev.voicedMs,
          nearPlayback,
          recentSpoken: this.recentSpoken(),
        });
        if (verdict === "noise") {
          this.goListening(false);
        } else if (verdict === "echo") {
          this.onEcho();
          if (this.state === "transcribing") this.goListening(false);
        } else {
          // The barge-in itself was already counted; judging its utterance against the previous
          // turn's playback end would reset the count on every self-interrupt.
          if (!fromBarge) this.markQuick(startedNearEnd);
          if (this.state !== "transcribing") return; // six in a row closed the session
          this.transcript = text;
          this.startTurn(text);
        }
      },
      (err: unknown) => {
        if (gen !== this.utterGen || ctrl.signal.aborted || this.state !== "transcribing") return;
        this.state = "error";
        this.error = dictationErrorMessage(err);
        this.ep.setMode("paused");
        this.emit();
      },
    );
  }

  private recentSpoken(): string[] {
    const cutoff = this.now() - RECENT_SPOKEN_MS;
    return this.spoken.filter((s) => s.endedAt === null || s.endedAt >= cutoff).map((s) => s.text);
  }

  private onEcho(): void {
    this.echoDrops += 1;
    if (this.echoDrops !== 2) return;
    if (this.bargeIn === "speech") {
      this.bargeIn = "tap";
      this.notice = VOICE_TAP_NOTICE;
    } else if (!this.deafDoubled) {
      this.deafMs *= 2; // under tap there is nothing to switch to: listen later instead
      this.deafDoubled = true;
    }
  }

  /** `quick`: a turn that came straight out of Lumogis's own voice. Six in a row end the session. */
  private markQuick(quick: boolean): void {
    if (!quick) {
      this.quickTurns = 0;
      return;
    }
    this.quickTurns += 1;
    if (this.quickTurns >= RUNAWAY_TURNS) this.closeWithError(VOICE_RUNAWAY);
  }

  // ── a turn ──────────────────────────────────────────────────────────────

  private startTurn(text: string): void {
    this.state = "thinking";
    this.answerText = "";
    this.notice = this.notice === VOICE_TAP_NOTICE ? this.notice : null;
    this.applyListenMode();
    this.emit();
    if (this.awaitingEnd !== null) {
      this.pendingSend = text; // the interrupted turn has not reported its end yet
      return;
    }
    this.sendNow(text);
  }

  private sendNow(text: string): void {
    const myTurn = ++this.turn;
    const ctrl = new AbortController();
    this.turnCtrl = ctrl;
    this.turnOpen = true;
    // A voice on the device makes nothing in advance: cutting later sentences only adds breaks.
    this.chunker = createSpeechChunker(undefined, this.d.queue.mode === "home");
    this.playedThisTurn = false;
    this.spoken = this.spoken.filter((s) => s.endedAt !== null);
    const afterStop = this.lastInterrupted;
    this.lastInterrupted = false;
    let ended = false;
    const sink: VoiceTurnSink = {
      signal: ctrl.signal,
      onDelta: (delta) => {
        if (myTurn === this.turn) this.onDelta(delta);
      },
      onEnd: (outcome, copy) => {
        if (ended) return;
        ended = true;
        this.onSinkEnd(myTurn, outcome, copy);
      },
    };
    void this.d.send(text, sink, { afterStop }).catch(() => sink.onEnd("error", VOICE_SEND_FAILED_COPY));
  }

  private onDelta(delta: string): void {
    if (this.state !== "thinking" && this.state !== "speaking") return;
    this.answerText += delta;
    for (const s of this.chunker.push(delta)) this.say(s);
    this.emit();
  }

  private say(sentence: string): void {
    this.spoken.push({ text: sentence, endedAt: null });
    this.d.queue.enqueue(sentence);
  }

  private onSinkEnd(myTurn: number, outcome: "complete" | "stopped" | "error", copy?: string): void {
    if (myTurn !== this.turn) {
      // The interrupted turn reporting its end releases the follow-up that waited for it.
      if (this.awaitingEnd === myTurn) {
        this.awaitingEnd = null;
        const text = this.pendingSend;
        this.pendingSend = null;
        if (text !== null && this.state === "thinking") this.sendNow(text);
      }
      return;
    }
    this.turnOpen = false;
    if (outcome === "stopped") {
      // Not ours (the page's own Stop): nothing more to say.
      this.d.queue.cancel();
      this.goListening(false);
      return;
    }
    if (outcome === "complete") for (const s of this.chunker.flush()) this.say(s);
    else this.notice = copy ?? VOICE_SEND_FAILED_COPY;
    this.emit();
    this.d.queue.end(); // queued audio plays out; the idle callback hands over to listening
  }

  // NOTE: a speech barge-in stops the answer at once, before the utterance is checked (ADR 375,
  // "a spoken interrupt is final"): a cough that passes the endpointer ends a good answer. If the
  // noisy-room check (Chunk P-4) sees more than one such stop in 5 minutes on a platform promoted
  // to "speech", that platform goes back to "tap" and the fix is a provisional interrupt here:
  // pause playback, and commit the stop only when the transcript guard says "send".
  private interruptAnswer(kind: "barge" | "tap"): void {
    const wasSpeaking = this.state === "speaking";
    const quick = kind === "barge" && wasSpeaking && this.now() - this.playStartedAt < QUICK_MS;
    this.d.queue.cancel();
    this.chunker = createSpeechChunker();
    if (this.turnOpen) {
      // The signal first, so a send that has not reached its fetch yet never goes out.
      this.turnCtrl?.abort();
      this.d.stopAnswer();
      this.awaitingEnd = this.turn;
      this.lastInterrupted = true;
      this.turn += 1; // the old sink is stale from here on
      this.turnOpen = false;
    }
    if (kind === "tap") {
      this.goListening(false);
    } else {
      // The endpointer already moved itself to "listening" with the speech it heard.
      this.state = "listening";
      this.d.capture.setTrackEnabled(true);
      this.emit();
    }
    // NOTE: this runs inside `ep.push` (a barge-in event). `markQuick` may close the loop, whose
    // teardown resets the endpointer mid-push; safe because `push` returns right after emitting.
    if (kind === "barge") this.markQuick(quick);
  }

  private onQueuePlaying(): void {
    if (this.state === "thinking") this.becomeSpeaking();
  }

  private becomeSpeaking(): void {
    this.playedThisTurn = true;
    this.playStartedAt = this.now();
    this.state = "speaking";
    this.applyListenMode();
    this.emit();
  }

  private onQueueIdle(): void {
    if (this.turnOpen) return;
    if (this.state !== "thinking" && this.state !== "speaking") return;
    const played = this.playedThisTurn;
    const t = this.now();
    if (played) this.playbackEndedAt = t;
    for (const s of this.spoken) if (s.endedAt === null) s.endedAt = t;
    this.goListening(played);
  }

  // ── listening, the hand-over, teardown ────────────────────────────

  /** Endpointer mode and mic track for the current state. */
  private applyListenMode(): void {
    const speaking = this.state === "thinking" || this.state === "speaking";
    if (!speaking) return;
    if (this.bargeIn === "speech") {
      this.ep.setMode("speaking");
      this.d.capture.setTrackEnabled(true);
    } else {
      this.ep.setMode("paused");
      this.d.capture.setTrackEnabled(false);
    }
  }

  private goListening(handover: boolean): void {
    this.clearDeaf();
    this.state = "listening";
    this.error = null;
    if (handover) {
      // Lumogis just stopped talking: the room's tail must not become a question.
      this.ep.setMode("paused");
      // A released microphone starts opening now, inside the deaf window.
      if (this.bargeIn === "tap") this.d.capture.setTrackEnabled(this.d.capture.releasesMic);
      const session = this.session;
      this.deafTimer = setTimeout(() => {
        this.deafTimer = null;
        if (session !== this.session || this.state !== "listening") return;
        this.d.capture.setTrackEnabled(true);
        this.ep.setMode("listening");
        this.emit();
      }, this.deafMs);
    } else {
      this.d.capture.setTrackEnabled(true);
      this.ep.setMode("listening");
    }
    this.emit();
  }

  private clearDeaf(): void {
    if (this.deafTimer !== null) clearTimeout(this.deafTimer);
    this.deafTimer = null;
  }

  private resetSession(): void {
    this.echoDrops = 0;
    this.quickTurns = 0;
    this.playbackEndedAt = 0;
    this.deafMs = HANDOVER_DEAF_MS;
    this.deafDoubled = false;
    this.bargeIn = this.d.bargeIn;
    this.bargeFlag = false;
    this.lastInterrupted = false;
    this.awaitingEnd = null;
    this.pendingSend = null;
    this.spoken = [];
    this.transcript = "";
    this.answerText = "";
    this.error = null;
    this.notice = null;
    this.fatal = false;
    this.heard = false;
    this.micLive = true;
    this.level = 0;
    this.lastCurrentFrame = null;
    this.droppedFrames = 0;
  }

  private teardown(): void {
    this.session += 1;
    this.utterGen += 1;
    this.transcribeCtrl?.abort();
    if (this.turnOpen) this.turnCtrl?.abort(); // no stopAnswer(): End stops audio, not the answer
    this.turn += 1;
    this.turnOpen = false;
    this.awaitingEnd = null;
    this.pendingSend = null;
    this.clearDeaf();
    this.d.queue.cancel();
    this.d.capture.close();
    this.ep.reset();
    this.heard = false;
  }

  private closeWithError(message: string): void {
    this.teardown();
    this.state = "error";
    this.error = message;
    this.fatal = true;
    this.emit();
  }

  private build(): VoiceSnapshot {
    return {
      state: this.state,
      level: this.level,
      transcript: this.transcript,
      answerText: this.answerText,
      error: this.error,
      notice: this.notice,
      fatal: this.fatal,
      heard: this.heard,
      mode: this.d.queue.mode,
      bargeIn: this.bargeIn,
      micReady: this.micLive && !(this.d.capture.releasesMic && this.deafTimer !== null),
      debug: { droppedFrames: this.droppedFrames },
    };
  }

  private emit(): void {
    this.snap = this.build();
    for (const l of this.listeners) l();
  }
}
