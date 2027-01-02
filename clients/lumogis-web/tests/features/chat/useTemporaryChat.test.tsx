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

/** The chunk Core flags when the model failed (LUM-1188). */
const modelError = (content: string): string =>
  `data: ${JSON.stringify({
    id: "c",
    object: "chat.completion.chunk",
    created: 1,
    model: "claude",
    choices: [{ index: 0, delta: { content }, finish_reason: null }],
    lumogis: { error: true },
  })}\n\n`;
const FAILED = "The model could not answer.";
const failed = (...before: string[]): Response =>
  stream([...before, modelError(FAILED), chunk("", "stop"), "data: [DONE]\n\n"]);
const step = `data: ${JSON.stringify({
  choices: [{ index: 0, delta: {}, finish_reason: null }],
  lumogis: { step: { kind: "tool", label: "Searched your files", write: false, ran: true } },
})}\n\n`;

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

  it("LUM-1188: a model error on a new question is an error turn with the sentence and no text; Retry asks again without it", async () => {
    const { hook, bodies, cb } = setup([() => failed(), () => ok("a1"), () => ok("a2")]);
    await act(() => hook.result.current.send("q1"));
    expect(hook.result.current.turns).toEqual([
      expect.objectContaining({ question: "q1", text: "", state: "error", errorDetail: FAILED }),
    ]);
    // The turn's own row says it, so no error line says it again (LUM-1191).
    expect(cb.onError).not.toHaveBeenCalledWith(FAILED);
    expect(cb.onAnnounce).toHaveBeenCalledWith(FAILED);
    expect(cb.onAnnounce).not.toHaveBeenCalledWith("Lumogis answered");
    await act(() => hook.result.current.retry());
    await act(() => hook.result.current.send("q2"));
    expect(bodies[1]!.messages).toEqual([{ role: "user", content: "q1" }]);
    expect(JSON.stringify(bodies[2]!.messages)).not.toContain(FAILED);
  });

  it("LUM-1188: a model error on an edit puts all earlier turns back and reopens the edit box", async () => {
    const { hook, cb } = setup([() => ok("a1"), () => ok("a2"), () => failed()]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.send("q2"));
    const before = hook.result.current.turns;
    const id = before[0]!.userMessageId;
    await act(() => hook.result.current.edit(id, "q1 edited"));
    expect(hook.result.current.turns).toEqual(before);
    expect(cb.onReopenEdit).toHaveBeenCalledWith(id, "q1 edited");
    expect(cb.onError).toHaveBeenLastCalledWith(FAILED);
  });

  it("LUM-1188: a model error on a regenerate keeps the old answer", async () => {
    const { hook } = setup([() => ok("old"), () => failed()]);
    await act(() => hook.result.current.send("q1"));
    const before = hook.result.current.turns;
    await act(() => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual(before);
  });

  it("LUM-1188: the blank piece after a tool round is not answer text: the old answer comes back", async () => {
    const { hook } = setup([() => ok("old"), () => failed(step, chunk("\n\n"))]);
    await act(() => hook.result.current.send("q1"));
    const before = hook.result.current.turns;
    await act(() => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual(before);
  });

  it("LUM-1188: a blank piece is kept in the text of an answer", async () => {
    const { hook } = setup([() => stream([chunk("\n\n"), chunk("after"), chunk("", "stop"), "data: [DONE]\n\n"])]);
    await act(() => hook.result.current.send("q1"));
    expect(hook.result.current.turns[0]!.text).toBe("\n\nafter");
    expect(hook.result.current.turns[0]!.state).toBe("complete");
  });

  it("LUM-1188: a model error after some text keeps the text without the sentence and leaves it out of the next request", async () => {
    const { hook, bodies } = setup([() => failed(chunk("half")), () => ok("a2")]);
    await act(() => hook.result.current.send("q1"));
    expect(hook.result.current.turns[0]).toMatchObject({ text: "half", state: "error", errorDetail: FAILED });
    await act(() => hook.result.current.send("q2"));
    expect(bodies[1]!.messages).toEqual([{ role: "user", content: "q2" }]);
  });

  const wrote = `data: ${JSON.stringify({
    choices: [{ index: 0, delta: {}, finish_reason: null }],
    lumogis: { step: { kind: "tool", label: "Sent an email", write: true, ran: true } },
  })}\n\n`;

  it.each(["edit", "regenerate"] as const)(
    "LUM-1188: a model error on an %s after a write action ran keeps the new turn and its step",
    async (how) => {
      const { hook, cb } = setup([() => ok("old"), () => failed(wrote, chunk("\n\n"))]);
      await act(() => hook.result.current.send("q1"));
      const id = hook.result.current.turns[0]!.userMessageId;
      await act(() => (how === "edit" ? hook.result.current.edit(id, "q1b") : hook.result.current.regenerate()));
      expect(hook.result.current.turns).toEqual([
        expect.objectContaining({ state: "error", errorDetail: FAILED }),
      ]);
      expect(hook.result.current.turns[0]!.steps).toEqual([expect.objectContaining({ write: true, ran: true })]);
      expect(cb.onReopenEdit).not.toHaveBeenCalled();
      expect(cb.onError).not.toHaveBeenCalledWith(FAILED);
      expect(cb.onAnnounce).toHaveBeenCalledWith(FAILED);
    },
  );

  const approved = { id: "d1", digest: "abc", model: "claude" };

  it("LUM-1188: a model error on an approved cleaned question gives the question back to the composer", async () => {
    const { hook, cb } = setup([() => failed()]);
    await act(() => hook.result.current.send("q1", approved));
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).toHaveBeenCalledWith("q1");
    expect(cb.onError).toHaveBeenLastCalledWith(FAILED);
    expect(cb.onAnnounce).not.toHaveBeenCalledWith("Lumogis answered");
  });

  it("LUM-1188: a model error on an approved cleaned question after a write action ran stays as a failed turn", async () => {
    const { hook, cb } = setup([() => failed(wrote)]);
    await act(() => hook.result.current.send("q1", approved));
    expect(hook.result.current.turns).toEqual([expect.objectContaining({ question: "q1", state: "error" })]);
    expect(cb.onRestoreComposer).not.toHaveBeenCalled();
  });

  it("LUM-1188: Stop after a model error has arrived wins: nothing is shown as failed", async () => {
    let arrived = false;
    const { hook, cb } = setup([
      (init) => {
        const res = stream([modelError(FAILED)], { hold: true, signal: init.signal as AbortSignal });
        arrived = true;
        return res;
      },
    ]);
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = hook.result.current.send("q1");
    });
    await waitFor(() => expect(arrived).toBe(true));
    // Let the flagged chunk be read before Stop.
    await act(() => new Promise<void>((r) => setTimeout(r, 30)));
    act(() => hook.result.current.stop());
    await act(() => pending);
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).toHaveBeenCalledWith("q1");
    expect(cb.onAnnounce).toHaveBeenCalledWith("Answer stopped");
    expect(cb.onError).not.toHaveBeenCalledWith(FAILED);
  });

  const emptyAnswer = (...before: string[]): Response => stream([...before, chunk("", "stop"), "data: [DONE]\n\n"]);

  it("a regenerate with an empty answer after a write action ran keeps the new turn and its step", async () => {
    const { hook } = setup([() => ok("old"), () => emptyAnswer(wrote)]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual([expect.objectContaining({ state: "error", text: "" })]);
    expect(hook.result.current.turns[0]!.steps).toEqual([expect.objectContaining({ write: true, ran: true })]);
  });

  it("a regenerate with an empty answer and no write action puts the old answer back", async () => {
    const { hook } = setup([() => ok("old"), () => emptyAnswer(step)]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual([expect.objectContaining({ state: "complete", text: "old" })]);
  });

  /** Send, wait for the step to arrive, press Stop. */
  async function stopAfterStep(hook: ReturnType<typeof setup>["hook"], go: () => Promise<void>): Promise<void> {
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = go();
    });
    await waitFor(() => expect(hook.result.current.turns.at(-1)?.steps).toHaveLength(1));
    act(() => hook.result.current.stop());
    await act(() => pending);
  }
  const held = (...parts: string[]) => (init: RequestInit): Response =>
    stream(parts, { hold: true, signal: init.signal as AbortSignal });

  it.each([undefined, approved])(
    "Stop after a write action ran on a new question keeps the turn and its step (cleaned: %o)",
    async (cleaned) => {
      const { hook, cb } = setup([held(wrote, chunk("\n\n"))]);
      await stopAfterStep(hook, () => hook.result.current.send("q1", cleaned));
      expect(hook.result.current.turns).toEqual([expect.objectContaining({ question: "q1", state: "aborted" })]);
      expect(hook.result.current.turns[0]!.steps).toEqual([expect.objectContaining({ write: true, ran: true })]);
      expect(cb.onRestoreComposer).not.toHaveBeenCalled();
      expect(cb.onAnnounce).toHaveBeenCalledWith("Answer stopped");
    },
  );

  it.each(["edit", "regenerate"] as const)(
    "Stop on an %s after a write action ran keeps the new turn and its step",
    async (how) => {
      const { hook, bodies, cb } = setup([() => ok("a1"), () => ok("old"), held(wrote), () => ok("a3")]);
      await act(() => hook.result.current.send("q1"));
      await act(() => hook.result.current.send("q2"));
      const first = hook.result.current.turns[0]!;
      const id = hook.result.current.turns[1]!.userMessageId;
      await stopAfterStep(hook, () =>
        how === "edit" ? hook.result.current.edit(id, "q2b") : hook.result.current.regenerate(),
      );
      expect(hook.result.current.turns).toEqual([
        first,
        expect.objectContaining({ question: how === "edit" ? "q2b" : "q2", text: "", state: "aborted" }),
      ]);
      expect(hook.result.current.turns[1]!.steps).toEqual([expect.objectContaining({ write: true, ran: true })]);
      expect(cb.onReopenEdit).not.toHaveBeenCalled();
      expect(cb.onRestoreComposer).not.toHaveBeenCalled();
      // The stopped turn has no answer, so it is not sent back as an empty one.
      await act(() => hook.result.current.send("q3"));
      expect(bodies[3]!.messages).toEqual([
        { role: "user", content: "q1" },
        { role: "assistant", content: "a1" },
        { role: "user", content: "q3" },
      ]);
    },
  );

  it("Stop after a read-only step on a new question removes it and gives the text back", async () => {
    const { hook, cb } = setup([held(step)]);
    await stopAfterStep(hook, () => hook.result.current.send("q1"));
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).toHaveBeenCalledWith("q1");
  });

  it("Stop on a regenerate after a read-only step puts the old answer back", async () => {
    const { hook } = setup([() => ok("old"), held(step)]);
    await act(() => hook.result.current.send("q1"));
    const before = hook.result.current.turns;
    await stopAfterStep(hook, () => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual(before);
  });

  it("an edit whose answer is only a zero character puts the earlier turns back", async () => {
    const { hook, cb } = setup([() => ok("a1"), () => ok("a2"), () => ok("\0")]);
    await act(() => hook.result.current.send("q1"));
    await act(() => hook.result.current.send("q2"));
    const before = hook.result.current.turns;
    const id = before[0]!.userMessageId;
    await act(() => hook.result.current.edit(id, "q1b"));
    expect(hook.result.current.turns).toEqual(before);
    expect(cb.onReopenEdit).toHaveBeenCalledWith(id, "q1b");
  });

  // LUM-1191: Core says an action is starting before it knows how it ends.
  const started = `data: ${JSON.stringify({
    choices: [{ index: 0, delta: {}, finish_reason: null }],
    lumogis: { action_started: true },
  })}\n\n`;

  /** Send, wait for the action to start, press Stop. */
  async function stopAfterStart(hook: ReturnType<typeof setup>["hook"], go: () => Promise<void>): Promise<void> {
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = go();
    });
    await waitFor(() => expect(hook.result.current.turns.at(-1)?.actionStarted).toBe(true));
    act(() => hook.result.current.stop());
    await act(() => pending);
  }

  it("Stop while an action runs keeps the turn as stopped and gives nothing back", async () => {
    const { hook, cb } = setup([held(started)]);
    await stopAfterStart(hook, () => hook.result.current.send("q1"));
    expect(hook.result.current.turns).toEqual([
      expect.objectContaining({ question: "q1", state: "aborted", actionStarted: true }),
    ]);
    expect(cb.onRestoreComposer).not.toHaveBeenCalled();
  });

  it("Stop while an action of a regenerate runs keeps the new turn", async () => {
    const { hook } = setup([() => ok("old"), held(started)]);
    await act(() => hook.result.current.send("q1"));
    await stopAfterStart(hook, () => hook.result.current.regenerate());
    expect(hook.result.current.turns).toEqual([expect.objectContaining({ text: "", state: "aborted" })]);
  });

  it.each([false, true])(
    "a connection lost while an action runs keeps the turn (regenerate: %s)",
    async (again) => {
      const cut = (): Response => stream([started]);
      const { hook } = setup(again ? [() => ok("old"), cut] : [cut]);
      await act(() => hook.result.current.send("q1"));
      if (again) await act(() => hook.result.current.regenerate());
      expect(hook.result.current.turns).toEqual([
        expect.objectContaining({ question: "q1", text: "", state: "error", actionStarted: true }),
      ]);
    },
  );

  it("once the round is over, a step that did not write lets Stop give the text back", async () => {
    const { hook, cb } = setup([held(started, step, chunk("\n\n"))]);
    await stopAfterStep(hook, () => hook.result.current.send("q1"));
    expect(hook.result.current.turns).toEqual([]);
    expect(cb.onRestoreComposer).toHaveBeenCalledWith("q1");
  });
});
