// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the summarise → poll → continue state machine behind "Start a new chat with a
// summary" (LUM-1013). Fake timers drive the 3 s poll. W14, W15.

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, type ApiClient } from "../../../src/api/client";
import {
  SUMMARY_MAX_POLLS,
  SUMMARY_POLL_MS,
  useSummaryCarryOver,
} from "../../../src/features/chat/useSummaryCarryOver";

const SEED = [{ role: "user" as const, content: "[Prior conversation context]\nSummary: roof quotes" }];

type Status = "queued" | "up_to_date" | "pending" | "empty" | "unavailable";

/** A client whose `/summarise` answers the given statuses in order (the last repeats). */
function makeClient(statuses: Status[], continueImpl?: () => Promise<unknown>) {
  let i = 0;
  const calls: Array<{ path: string; body: unknown }> = [];
  const postJson = vi.fn(async (path: string, body: unknown) => {
    calls.push({ path, body });
    if (path.endsWith("/summarise")) {
      const status = statuses[Math.min(i, statuses.length - 1)]!;
      i += 1;
      return { status };
    }
    if (path.endsWith("/continue")) {
      return continueImpl ? continueImpl() : { seed_messages: SEED, conversation_id: null };
    }
    throw new Error(`unexpected ${path}`);
  });
  const summariseCalls = () => calls.filter((c) => c.path.endsWith("/summarise")).length;
  return { client: { postJson } as unknown as ApiClient, calls, summariseCalls };
}

function setup(statuses: Status[], continueImpl?: () => Promise<unknown>) {
  const fake = makeClient(statuses, continueImpl);
  const onSeed = vi.fn();
  const onPlain = vi.fn();
  const hook = renderHook(() => useSummaryCarryOver(fake.client, "chat-1", onSeed, onPlain));
  return { ...fake, onSeed, onPlain, hook };
}

/** Let pending promises settle, then move the fake clock. */
async function tick(ms = SUMMARY_POLL_MS): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("useSummaryCarryOver — happy path (W14)", () => {
  it("queued → pending → up_to_date → continue with summary_only → onSeed", async () => {
    const { hook, calls, onSeed, onPlain } = setup(["queued", "pending", "up_to_date"]);
    expect(hook.result.current.state).toBe("idle");

    await act(async () => {
      hook.result.current.start();
    });
    expect(hook.result.current.state).toBe("working");
    await tick(); // poll 1: pending
    expect(onSeed).not.toHaveBeenCalled();
    expect(hook.result.current.state).toBe("working");
    await tick(); // poll 2: up_to_date → continue

    expect(onSeed).toHaveBeenCalledTimes(1);
    expect(onSeed).toHaveBeenCalledWith(SEED);
    expect(onPlain).not.toHaveBeenCalled();
    const cont = calls.find((c) => c.path.endsWith("/continue"));
    expect(cont?.path).toBe("/api/v1/conversations/chat-1/continue");
    expect(cont?.body).toEqual({ summary_only: true });
    expect(hook.result.current.state).toBe("idle");
  });

  it("continues at once when the summary is already up to date", async () => {
    const { hook, onSeed, summariseCalls } = setup(["up_to_date"]);
    await act(async () => {
      hook.result.current.start();
    });
    expect(onSeed).toHaveBeenCalledWith(SEED);
    expect(summariseCalls()).toBe(1);
  });
});

describe("useSummaryCarryOver — failures (W15)", () => {
  it("unavailable → state unavailable, no continue", async () => {
    const { hook, calls, onSeed } = setup(["unavailable"]);
    await act(async () => {
      hook.result.current.start();
    });
    expect(hook.result.current.state).toBe("unavailable");
    expect(onSeed).not.toHaveBeenCalled();
    expect(calls.some((c) => c.path.endsWith("/continue"))).toBe(false);
  });

  it("empty → a plain new chat, no continue", async () => {
    const { hook, calls, onSeed, onPlain } = setup(["empty"]);
    await act(async () => {
      hook.result.current.start();
    });
    expect(onPlain).toHaveBeenCalledTimes(1);
    expect(onSeed).not.toHaveBeenCalled();
    expect(calls.some((c) => c.path.endsWith("/continue"))).toBe(false);
  });

  it("a second queued during the poll (the job died) → failed", async () => {
    const { hook, onSeed } = setup(["queued", "queued"]);
    await act(async () => {
      hook.result.current.start();
    });
    await tick();
    expect(hook.result.current.state).toBe("failed");
    expect(onSeed).not.toHaveBeenCalled();
  });

  it("pending for 60 polls (180 s) → failed", async () => {
    const { hook, summariseCalls, onSeed } = setup(["queued", "pending"]);
    await act(async () => {
      hook.result.current.start();
    });
    for (let i = 0; i < SUMMARY_MAX_POLLS - 1; i += 1) await tick();
    expect(hook.result.current.state).toBe("working");
    await tick();
    expect(hook.result.current.state).toBe("failed");
    expect(summariseCalls()).toBe(1 + SUMMARY_MAX_POLLS);
    expect(onSeed).not.toHaveBeenCalled();
  });

  it("409 summary_not_ready on continue → failed", async () => {
    const { hook, onSeed } = setup(["up_to_date"], async () => {
      throw new ApiError(409, "summary_not_ready");
    });
    await act(async () => {
      hook.result.current.start();
    });
    expect(hook.result.current.state).toBe("failed");
    expect(onSeed).not.toHaveBeenCalled();
  });

  it("a network error on the first summarise → failed", async () => {
    const fake = makeClient(["queued"]);
    (fake.client.postJson as unknown as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error("offline"));
    const hook = renderHook(() => useSummaryCarryOver(fake.client, "chat-1", vi.fn(), vi.fn()));
    await act(async () => {
      hook.result.current.start();
    });
    expect(hook.result.current.state).toBe("failed");
  });

  it("unmount mid-poll stops everything: no more calls, no seed", async () => {
    const { hook, summariseCalls, onSeed } = setup(["queued", "pending", "up_to_date"]);
    await act(async () => {
      hook.result.current.start();
    });
    expect(summariseCalls()).toBe(1);
    hook.unmount();
    await tick(SUMMARY_POLL_MS * 5);
    expect(summariseCalls()).toBe(1);
    expect(onSeed).not.toHaveBeenCalled();
  });

  it("after failed, start() again with up_to_date continues (retry works)", async () => {
    const statuses: Status[] = ["queued", "queued", "up_to_date"];
    const { hook, onSeed } = setup(statuses);
    await act(async () => {
      hook.result.current.start();
    });
    await tick();
    expect(hook.result.current.state).toBe("failed");

    await act(async () => {
      hook.result.current.start();
    });
    expect(onSeed).toHaveBeenCalledWith(SEED);
  });
});
