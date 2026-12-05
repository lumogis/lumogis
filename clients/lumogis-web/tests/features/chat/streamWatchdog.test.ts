// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatIdleTimeout, createStreamWatchdog } from "../../../src/features/chat/streamWatchdog";

describe("streamWatchdog", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("ChatIdleTimeout carries its name and message", () => {
    const e = new ChatIdleTimeout();
    expect(e).toBeInstanceOf(Error);
    expect(e.name).toBe("ChatIdleTimeout");
    expect(e.message).toBe("Lumogis stopped responding.");
  });

  it("gives the headers 120 s: 119 s is quiet, 120 s fires", () => {
    const onIdle = vi.fn();
    createStreamWatchdog({ onIdle });
    vi.advanceTimersByTime(119_000);
    expect(onIdle).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1_000);
    expect(onIdle).toHaveBeenCalledTimes(1);
  });

  it("after the headers, 45 s of silence fires once", () => {
    const onIdle = vi.fn();
    const wd = createStreamWatchdog({ onIdle });
    vi.advanceTimersByTime(60_000);
    wd.headers();
    vi.advanceTimersByTime(44_000);
    expect(onIdle).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1_000);
    expect(onIdle).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(200_000);
    expect(onIdle).toHaveBeenCalledTimes(1);
  });

  it("activity every 10 s keeps it alive for two minutes", () => {
    const onIdle = vi.fn();
    const wd = createStreamWatchdog({ onIdle });
    wd.headers();
    for (let i = 0; i < 12; i++) {
      vi.advanceTimersByTime(10_000);
      wd.activity();
    }
    expect(onIdle).not.toHaveBeenCalled();
  });

  it("says still working once after 20 s with no token", () => {
    const onQuiet = vi.fn();
    const wd = createStreamWatchdog({ onIdle: vi.fn(), onQuiet });
    wd.headers();
    vi.advanceTimersByTime(19_000);
    expect(onQuiet).not.toHaveBeenCalled();
    wd.activity();
    vi.advanceTimersByTime(1_000);
    expect(onQuiet).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(10_000);
    wd.activity();
    vi.advanceTimersByTime(30_000);
    expect(onQuiet).toHaveBeenCalledTimes(1);
  });

  it("does not say still working after a token", () => {
    const onQuiet = vi.fn();
    const wd = createStreamWatchdog({ onIdle: vi.fn(), onQuiet });
    wd.headers();
    vi.advanceTimersByTime(5_000);
    wd.token();
    vi.advanceTimersByTime(60_000);
    expect(onQuiet).not.toHaveBeenCalled();
  });

  it("stop() cancels every timer", () => {
    const onIdle = vi.fn();
    const onQuiet = vi.fn();
    const wd = createStreamWatchdog({ onIdle, onQuiet });
    wd.headers();
    wd.stop();
    vi.advanceTimersByTime(300_000);
    expect(onIdle).not.toHaveBeenCalled();
    expect(onQuiet).not.toHaveBeenCalled();
  });
});
