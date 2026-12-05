// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the temporary chat's turn machine (LUM-1014). A mocked `client.fetch` streams
// what Core would (chat-completion chunks, no saved ids). What this proves: the second request
// carries the first turn; a failed or stopped replace puts the earlier turns back exactly; a
// failed new question stays as "not sent"; text already streamed is kept; every body has
// exactly `messages`, `model` and `stream`.

import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../../src/api/client";
import { useTemporaryChat, type UseTemporaryChatArgs } from "../../../src/features/chat/useTemporaryChat";

function chunk(content: string, finish: "stop" | null = null): string {
  return `data: ${JSON.stringify({
    id: "c",
    object: "chat.completion.chunk",
    created: 1,
    model: "claude",
    choices: [{ index: 0, delta: content === "" ? {} : { content }, finish_reason: finish }],
  })}\n\n`;
}

function stream(parts: string[], opts: { hold?: boolean; signal?: AbortSignal } = {}): Response {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      for (const p of parts) c.enqueue(enc.encode(p));
      if (opts.hold) {
        opts.signal?.addEventListener("abort", () => {
          try {
            c.error(new DOMException("aborted", "AbortError"));
          } catch {
            // already closed
          }
        });
        return;
      }
      c.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const ok = (text: string): Response => stream([chunk(text), chunk("", "stop"), "data: [DONE]\n\n"]);

function setup(responses: Array<(init: RequestInit) => Response | Promise<Response>>) {
  const bodies: Array<Record<string, unknown>> = [];
  let i = 0;
  const fetch = vi.fn(async (_url: string, init: RequestInit) => {
    bodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
    const next = responses[i++] ?? (() => ok("fallback"));
    return next(init);
  });
  const client = { fetch } as unknown as ApiClient;
  const cb = {
    onError: vi.fn(),
    onRestoreComposer: vi.fn(),
    onReopenEdit: vi.fn(),
    onAnnounce: vi.fn(),
  };
  const args: UseTemporaryChatArgs = { client, model: "claude", ...cb };
  const hook = renderHook(() => useTemporaryChat(args));
  return { hook, bodies, cb, fetch };
}

describe("useTemporaryChat", () => {
  it("the second send carries the first turn, and the thread shows both", async () => {
    const { hook, bodies } = setup([() => ok("a1"), () => ok("a2")]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.send("q2"));
    expect(bodies[1]!.messages).toEqual([
      { role: "user", content: "q1" },
      { role: "assistant", content: "a1" },
      { role: "user", content: "q2" },
    ]);
    expect(hook.result.current.turns.map((t) => [t.question, t.text, t.state])).toEqual([
      ["q1", "a1", "complete"],
      ["q2", "a2", "complete"],
    ]);
  });

  it("every request body is exactly messages, model and stream", async () => {
    const { hook, bodies } = setup([() => ok("a1"), () => ok("a2"), () => ok("a3")]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.regenerate());
    await act(() => hook.result.current.edit(hook.result.current.turns[0]!.userMessageId, "q1b"));
    for (const b of bodies) expect(Object.keys(b).sort()).toEqual(["messages", "model", "stream"]);
  });

  it("an edit that fails with 503 leaves the thread as it was and reopens the edit box", async () => {
    const { hook, cb } = setup([
      () => ok("a1"),
      () => new Response(JSON.stringify({ detail: { error: "llm_provider_unavailable" } }), { status: 503 }),
    ]);
    await act(() => hook.result.current.send("q1"));
    const before = hook.result.current.turns;
    const id = before[0]!.userMessageId;
    await act(() => hook.result.current.edit(id, "q1 edited"));
    expect(hook.result.current.turns).toEqual(before);
    expect(cb.onReopenEdit).toHaveBeenCalledWith(id, "q1 edited");
    expect(cb.onError).toHaveBeenLastCalledWith(expect.any(String));
  });

  it("Stop before the first delta of a regenerate keeps the old answer and shows no error", async () => {
    const { hook, cb } = setup([() => ok("old"), (init) => stream([], { hold: true, signal: init.signal as AbortSignal })]);
    await act(() => hook.result.current.send("q1"));
    const before = hook.result.current.turns;
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = hook.result.current.regenerate();
    });
    await waitFor(() => expect(hook.result.current.streaming).toBe(true));
    act(() => hook.result.current.stop());
    await act(() => pending);
    expect(hook.result.current.turns).toEqual(before);
    expect(cb.onError).not.toHaveBeenCalledWith(expect.stringMatching(/.+/));
  });

  it("a regenerate that breaks after text keeps the partial text as an error turn; the old answer is gone", async () => {
    const { hook } = setup([
      () => ok("old"),
      () => stream([chunk("new part"), "data: {not json\n\n"]),
    ]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.regenerate());
    const t = hook.result.current.turns;
    expect(t).toHaveLength(1);
    expect(t[0]!.text).toContain("new part");
    expect(t[0]!.state).toBe("error");
    expect(t[0]!.text).not.toContain("old");
  });

  it("a new question that fails before any text becomes 'not sent'; Retry sends the same history", async () => {
    const { hook, bodies } = setup([
      () => ok("a1"),
      () => new Response("{}", { status: 503 }),
      () => ok("a2"),
    ]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.send("q2"));
    expect(hook.result.current.turns[1]!.state).toBe("unsent");
    await act(() => hook.result.current.retry());
    expect(bodies[2]!.messages).toEqual(bodies[1]!.messages);
    expect(hook.result.current.turns.map((t) => t.state)).toEqual(["complete", "complete"]);
  });

  it("Stop after text keeps the partial answer as stopped, and the next send includes it", async () => {
    const { hook, bodies } = setup([
      (init) => stream([chunk("par")], { hold: true, signal: init.signal as AbortSignal }),
      () => ok("a2"),
    ]);
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = hook.result.current.send("q1");
    });
    await waitFor(() => expect(hook.result.current.turns[0]?.text).toBe("par"));
    act(() => hook.result.current.stop());
    await act(() => pending);
    expect(hook.result.current.turns[0]!.state).toBe("aborted");
    await act(() => hook.result.current.send("q2"));
    expect(bodies[1]!.messages).toEqual([
      { role: "user", content: "q1" },
      { role: "assistant", content: "par" },
      { role: "user", content: "q2" },
    ]);
  });

  it("Stop before anything arrives on a new question removes it and gives the text back", async () => {
    const { hook, cb } = setup([(init) => stream([], { hold: true, signal: init.signal as AbortSignal })]);
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = hook.result.current.send("q1");
    });
    await waitFor(() => expect(hook.result.current.streaming).toBe(true));
    act(() => hook.result.current.stop());
    await act(() => pending);
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).toHaveBeenCalledWith("q1");
  });

  it("unmounting aborts the request in flight", async () => {
    let signal: AbortSignal | undefined;
    const { hook } = setup([
      (init) => {
        signal = init.signal as AbortSignal;
        return stream([], { hold: true, signal });
      },
    ]);
    act(() => {
      void hook.result.current.send("q1");
    });
    await waitFor(() => expect(signal).toBeDefined());
    hook.unmount();
    expect(signal!.aborted).toBe(true);
  });

  it("reset while a turn waits for its first token leaves the thread empty and gives nothing back", async () => {
    const { hook, cb } = setup([(init) => stream([], { hold: true, signal: init.signal as AbortSignal })]);
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = hook.result.current.send("q1");
    });
    await waitFor(() => expect(hook.result.current.streaming).toBe(true));
    act(() => hook.result.current.reset());
    await act(() => pending);
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).not.toHaveBeenCalled();
  });

  it("the next send drops a question that was never sent, so Retry cannot re-ask the wrong turn", async () => {
    const { hook } = setup([() => new Response("{}", { status: 503 }), () => ok("a2")]);
    await act(() => hook.result.current.send("q1"));
    expect(hook.result.current.turns[0]!.state).toBe("unsent");
    await act(() => hook.result.current.send("q2"));
    expect(hook.result.current.turns.map((t) => t.question)).toEqual(["q2"]);
  });
});
