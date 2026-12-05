// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Stream watchdog (LUM-1015). Two limits on a chat request:
//
//  * before the response headers: `headersMs` (Core runs retrieval and saves the
//    turn first and sends no heartbeat yet);
//  * after the headers: `idleMs` without any byte (a token or a heartbeat
//    comment). `activity()` restarts it.
//
// Separately, `quietMs` after the headers with no token yet, `onQuiet` fires once
// ("still working"); `token()` cancels it. Pure timers, so fake timers drive it.

/** Abort reason when Lumogis went quiet; the page shows `IDLE_TIMEOUT_COPY`. */
export class ChatIdleTimeout extends Error {
  constructor() {
    super("Lumogis stopped responding.");
    this.name = "ChatIdleTimeout";
  }
}

export interface StreamWatchdogOptions {
  headersMs?: number;
  idleMs?: number;
  quietMs?: number;
  onQuiet?: () => void;
  onIdle: () => void;
}

export interface StreamWatchdog {
  /** The response headers arrived: switch to the idle limit and start the quiet timer. */
  headers(): void;
  /** Any bytes arrived (token or heartbeat): restart the idle limit. */
  activity(): void;
  /** The first answer token arrived: no "still working" note any more. */
  token(): void;
  stop(): void;
}

export function createStreamWatchdog(opts: StreamWatchdogOptions): StreamWatchdog {
  const headersMs = opts.headersMs ?? 120_000;
  const idleMs = opts.idleMs ?? 45_000;
  const quietMs = opts.quietMs ?? 20_000;

  let limitTimer: ReturnType<typeof setTimeout> | null = null;
  let quietTimer: ReturnType<typeof setTimeout> | null = null;
  let phase: "headers" | "idle" = "headers";
  let done = false;

  const clearLimit = (): void => {
    if (limitTimer !== null) clearTimeout(limitTimer);
    limitTimer = null;
  };
  const clearQuiet = (): void => {
    if (quietTimer !== null) clearTimeout(quietTimer);
    quietTimer = null;
  };
  const armLimit = (ms: number): void => {
    clearLimit();
    limitTimer = setTimeout(() => {
      limitTimer = null;
      if (done) return;
      done = true;
      clearQuiet();
      opts.onIdle();
    }, ms);
  };

  armLimit(headersMs);

  return {
    headers() {
      if (done) return;
      phase = "idle";
      armLimit(idleMs);
      clearQuiet();
      quietTimer = setTimeout(() => {
        quietTimer = null;
        if (!done) opts.onQuiet?.();
      }, quietMs);
    },
    activity() {
      if (done || phase !== "idle") return;
      armLimit(idleMs);
    },
    token() {
      clearQuiet();
    },
    stop() {
      done = true;
      clearLimit();
      clearQuiet();
    },
  };
}
