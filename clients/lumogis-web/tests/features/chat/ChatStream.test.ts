// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — chat-completion SSE parser.
// Parent plan §"Pass 1.2 item 7" + §Test cases line 1121
// ("Vitest unit: chat parser").

import { describe, expect, it, vi } from "vitest";

import { consumeChatStream } from "../../../src/features/chat/ChatStream";

function chunk(payload: object | "[DONE]"): string {
  const data = payload === "[DONE]" ? "[DONE]" : JSON.stringify(payload);
  return `data: ${data}\n\n`;
}

function streamFrom(parts: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const p of parts) controller.enqueue(encoder.encode(p));
      controller.close();
    },
  });
}

function makeChunkObject(content: string, opts: { finish?: "stop" | null; role?: "assistant" } = {}): object {
  return {
    id: "chatcmpl-lumogis",
    object: "chat.completion.chunk",
    created: 1_700_000_000,
    model: "claude",
    choices: [
      {
        index: 0,
        delta: {
          ...(opts.role !== undefined ? { role: opts.role } : {}),
          ...(content !== "" ? { content } : {}),
        },
        finish_reason: opts.finish ?? null,
      },
    ],
  };
}

describe("consumeChatStream", () => {
  const flagged = { ...makeChunkObject("The model failed."), lumogis: { error: true } };

  it("LUM-1188: a model error chunk goes to onModelError, not to onDelta", async () => {
    const onDelta = vi.fn();
    const onModelError = vi.fn();
    const stream = streamFrom([chunk(makeChunkObject("Hi")), chunk(flagged), chunk("[DONE]")]);
    await consumeChatStream(stream, { onDelta, onModelError });
    expect(onDelta.mock.calls).toEqual([["Hi"]]);
    expect(onModelError.mock.calls).toEqual([["The model failed."]]);
  });

  it("LUM-1188: without onModelError the error text goes to onDelta, as before", async () => {
    const onDelta = vi.fn();
    await consumeChatStream(streamFrom([chunk(flagged), chunk("[DONE]")]), { onDelta });
    expect(onDelta.mock.calls).toEqual([["The model failed."]]);
  });

  it("LUM-1013: reports the model Core ran once, from the first chunk", async () => {
    const onModel = vi.fn();
    const stream = streamFrom([
      chunk({ ...makeChunkObject("", { role: "assistant" }), model: "llama" }),
      chunk({ ...makeChunkObject("Hi"), model: "llama" }),
      chunk(makeChunkObject("!", { finish: "stop" })),
      chunk("[DONE]"),
    ]);
    await consumeChatStream(stream, { onDelta: vi.fn(), onModel });
    expect(onModel.mock.calls).toEqual([["llama"]]);
  });

  it("LUM-1013: reports thinking, valid steps and the context fit; never as answer text (W1)", async () => {
    const onDelta = vi.fn();
    const onThinking = vi.fn();
    const onStep = vi.fn();
    const onContext = vi.fn();
    const step = { kind: "tool", label: "Searched your files", write: false, ran: true };
    const docs = { kind: "documents", label: "Searched your documents", count: 3 };
    const stream = streamFrom([
      chunk({ ...makeChunkObject("", { role: "assistant" }), lumogis: { context: { history_dropped: 2, history_share: 1.4 } } }),
      chunk({ ...makeChunkObject(""), lumogis: { step: docs } }),
      chunk({ ...makeChunkObject(""), lumogis: { thinking: "Let me " } }),
      chunk({ ...makeChunkObject(""), lumogis: { thinking: "think." } }),
      chunk({ ...makeChunkObject(""), lumogis: { step } }),
      // Not valid: unknown kind, no label, not an object. Dropped, no error.
      chunk({ ...makeChunkObject(""), lumogis: { step: { kind: "other", label: "x" } } }),
      chunk({ ...makeChunkObject(""), lumogis: { step: { kind: "tool" } } }),
      chunk({ ...makeChunkObject(""), lumogis: { step: "Searched" } }),
      // Not valid: empty or non-string thinking.
      chunk({ ...makeChunkObject(""), lumogis: { thinking: "" } }),
      chunk({ ...makeChunkObject(""), lumogis: { thinking: 5 } }),
      chunk(makeChunkObject("The answer.", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onThinking, onStep, onContext });

    expect(onThinking.mock.calls).toEqual([["Let me "], ["think."]]);
    expect(onStep.mock.calls).toEqual([[docs], [step]]);
    expect(onContext).toHaveBeenCalledTimes(1);
    expect(onContext).toHaveBeenCalledWith({ history_dropped: 2, history_share: 1.4 });
    // The answer text is only the answer: no thinking, no step.
    expect(onDelta.mock.calls).toEqual([["The answer."]]);
  });

  it("LUM-1013: a context fit that is not two finite numbers is ignored (W1)", async () => {
    const onContext = vi.fn();
    const stream = streamFrom([
      chunk({ ...makeChunkObject(""), lumogis: { context: { history_dropped: 1 } } }),
      chunk({ ...makeChunkObject(""), lumogis: { context: { history_dropped: "1", history_share: 2 } } }),
      chunk({ ...makeChunkObject(""), lumogis: { context: { history_dropped: 1, history_share: null } } }),
      chunk({ ...makeChunkObject(""), lumogis: { context: null } }),
      chunk("[DONE]"),
    ]);
    await consumeChatStream(stream, { onDelta: vi.fn(), onContext });
    expect(onContext).not.toHaveBeenCalled();
  });

  it("LUM-1013: a stream without any thinking handler still delivers the answer", async () => {
    const onDelta = vi.fn();
    const stream = streamFrom([
      chunk({ ...makeChunkObject(""), lumogis: { thinking: "hmm", step: { kind: "tool", label: "x" } } }),
      chunk(makeChunkObject("Hi", { finish: "stop" })),
      chunk("[DONE]"),
    ]);
    await consumeChatStream(stream, { onDelta });
    expect(onDelta.mock.calls).toEqual([["Hi"]]);
  });

  it("LUM-876: reports lumogis.status via onStatus, never as answer text", async () => {
    const onDelta = vi.fn();
    const onStatus = vi.fn();
    const status = { code: "local_model_loading", message: "Loading model on your machine…" };
    const stream = streamFrom([
      chunk(makeChunkObject("", { role: "assistant" })),
      chunk({ ...makeChunkObject(""), lumogis: { status } }),
      chunk(makeChunkObject("Hi", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onStatus });

    expect(onStatus).toHaveBeenCalledTimes(1);
    expect(onStatus).toHaveBeenCalledWith(status);
    expect(onDelta.mock.calls).toEqual([["Hi"]]);
  });

  it("emits each non-empty content delta in order", async () => {
    const onDelta = vi.fn();
    const onDone = vi.fn();
    const onFinish = vi.fn();
    const stream = streamFrom([
      chunk(makeChunkObject("", { role: "assistant" })),
      chunk(makeChunkObject("Hello")),
      chunk(makeChunkObject(" world")),
      chunk(makeChunkObject("!", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onDone, onFinish });

    expect(onDelta).toHaveBeenCalledTimes(3);
    expect(onDelta.mock.calls.map((c) => c[0])).toEqual(["Hello", " world", "!"]);
    expect(onFinish).toHaveBeenCalledWith("stop");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("treats [DONE] as the terminal sentinel and stops early", async () => {
    const onDelta = vi.fn();
    const onDone = vi.fn();
    const stream = streamFrom([
      chunk(makeChunkObject("first")),
      chunk("[DONE]"),
      chunk(makeChunkObject("should-be-ignored")),
    ]);

    await consumeChatStream(stream, { onDelta, onDone });

    expect(onDelta).toHaveBeenCalledTimes(1);
    expect(onDelta).toHaveBeenCalledWith("first");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("re-assembles a chunk that is split across two transport reads", async () => {
    const onDelta = vi.fn();
    const onDone = vi.fn();
    const full = chunk(makeChunkObject("partial"));
    const halfwayPoint = Math.floor(full.length / 2);
    const stream = streamFrom([full.slice(0, halfwayPoint), full.slice(halfwayPoint), chunk("[DONE]")]);

    await consumeChatStream(stream, { onDelta, onDone });

    expect(onDelta).toHaveBeenCalledTimes(1);
    expect(onDelta).toHaveBeenCalledWith("partial");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("emits multiple deltas when several events arrive in a single transport read", async () => {
    const onDelta = vi.fn();
    const onDone = vi.fn();
    const big =
      chunk(makeChunkObject("a")) + chunk(makeChunkObject("b")) + chunk(makeChunkObject("c"));
    const stream = streamFrom([big, chunk("[DONE]")]);

    await consumeChatStream(stream, { onDelta, onDone });

    expect(onDelta.mock.calls.map((c) => c[0])).toEqual(["a", "b", "c"]);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("ignores chunks with empty delta.content", async () => {
    const onDelta = vi.fn();
    const onDone = vi.fn();
    const stream = streamFrom([
      chunk(makeChunkObject("", { role: "assistant" })),
      chunk(makeChunkObject("hi")),
      chunk(makeChunkObject("", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onDone });

    expect(onDelta).toHaveBeenCalledTimes(1);
    expect(onDelta).toHaveBeenCalledWith("hi");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("calls onError with malformed_chunk for non-JSON data, then keeps going", async () => {
    const onDelta = vi.fn();
    const onError = vi.fn();
    const onDone = vi.fn();
    const stream = streamFrom([
      "data: not-json\n\n",
      chunk(makeChunkObject("recovered")),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onError, onDone });

    expect(onError).toHaveBeenCalledWith("malformed_chunk");
    expect(onDelta).toHaveBeenCalledWith("recovered");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("reports empty_response_body when body is null and still calls onDone", async () => {
    const onError = vi.fn();
    const onDone = vi.fn();

    await consumeChatStream(null, { onDelta: vi.fn(), onError, onDone });

    expect(onError).toHaveBeenCalledWith("empty_response_body");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("treats AbortError as a clean termination (no onError, single onDone)", async () => {
    const onError = vi.fn();
    const onDone = vi.fn();

    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(chunk(makeChunkObject("partial"))));
      },
      pull() {
        const err = new Error("aborted");
        err.name = "AbortError";
        throw err;
      },
    });

    await consumeChatStream(stream, { onDelta: vi.fn(), onError, onDone });

    expect(onError).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("surfaces a generic transport error via onError and finalises onDone", async () => {
    const onError = vi.fn();
    const onDone = vi.fn();

    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(chunk(makeChunkObject("partial"))));
      },
      pull() {
        throw new Error("network reset");
      },
    });

    await consumeChatStream(stream, { onDelta: vi.fn(), onError, onDone });

    expect(onError).toHaveBeenCalledWith("network reset");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("stays silent when an event has no choices array", async () => {
    const onDelta = vi.fn();
    const onError = vi.fn();
    const onDone = vi.fn();
    const stream = streamFrom([
      `data: ${JSON.stringify({ id: "x", object: "chat.completion.chunk", created: 1, model: "m", choices: [] })}\n\n`,
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onError, onDone });

    expect(onDelta).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("parses lumogis.context_citations on the first chunk", async () => {
    const onContextCitations = vi.fn();
    const stream = streamFrom([
      chunk({
        ...makeChunkObject("", { role: "assistant" }),
        lumogis: {
          context_citations: [
            { chunk_index: 4, file_path: "/doc.pdf", score: 0.9, score_kind: "rerank" },
          ],
        },
      }),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta: vi.fn(), onContextCitations, onDone: vi.fn() });

    expect(onContextCitations).toHaveBeenCalledWith([
      { chunk_index: 4, file_path: "/doc.pdf", score: 0.9, score_kind: "rerank" },
    ]);
  });

  it("LUM-994: reports the saved turn's ids from lumogis.conversation, never as answer text", async () => {
    const onDelta = vi.fn();
    const onConversation = vi.fn();
    const conversation = {
      conversation_id: "00000000-0000-4000-8000-000000000001",
      user_message_id: "00000000-0000-4000-8000-000000000002",
      assistant_message_id: "00000000-0000-4000-8000-000000000003",
    };
    const stream = streamFrom([
      chunk({ ...makeChunkObject("", { role: "assistant" }), lumogis: { conversation } }),
      chunk(makeChunkObject("Hi", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onConversation });

    expect(onConversation).toHaveBeenCalledTimes(1);
    expect(onConversation).toHaveBeenCalledWith(conversation);
    expect(onDelta.mock.calls).toEqual([["Hi"]]);
  });

  it("LUM-994: ignores a lumogis.conversation that is not three ids (a turn that was not saved)", async () => {
    const onConversation = vi.fn();
    const stream = streamFrom([
      chunk({
        ...makeChunkObject("", { role: "assistant" }),
        lumogis: { conversation: { conversation_id: "c", user_message_id: 7 } },
      }),
      chunk(makeChunkObject("Hi")),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta: vi.fn(), onConversation });

    expect(onConversation).not.toHaveBeenCalled();
  });

  it("LUM-1017: reports lumogis.attachments via onAttachments, never as answer text", async () => {
    const onDelta = vi.fn();
    const onAttachments = vi.fn();
    const attachments = [
      { attachment_id: "a1", image_sent: false, text: "none" },
      { attachment_id: "a2", image_sent: true, text: "whole" },
    ];
    const stream = streamFrom([
      chunk({ ...makeChunkObject("", { role: "assistant" }), lumogis: { attachments } }),
      chunk(makeChunkObject("Hi", { finish: "stop" })),
      chunk("[DONE]"),
    ]);

    await consumeChatStream(stream, { onDelta, onAttachments });

    expect(onAttachments).toHaveBeenCalledTimes(1);
    expect(onAttachments).toHaveBeenCalledWith(attachments);
    expect(onDelta.mock.calls).toEqual([["Hi"]]);
  });

  it("LUM-1017: a stream with no lumogis.attachments never calls onAttachments", async () => {
    const onAttachments = vi.fn();
    const stream = streamFrom([chunk(makeChunkObject("Hi", { finish: "stop" })), chunk("[DONE]")]);
    await consumeChatStream(stream, { onDelta: vi.fn(), onAttachments });
    expect(onAttachments).not.toHaveBeenCalled();
  });

  it("LUM-1015: onActivity fires for a heartbeat-only chunk and onDelta does not", async () => {
    const onDelta = vi.fn();
    const onActivity = vi.fn();
    const stream = streamFrom([": ping\n\n", ": ping\n\n", chunk(makeChunkObject("Hi")), chunk("[DONE]")]);

    await consumeChatStream(stream, { onDelta, onActivity });

    expect(onActivity).toHaveBeenCalledTimes(4);
    expect(onDelta).toHaveBeenCalledTimes(1);
    expect(onDelta).toHaveBeenCalledWith("Hi");
  });

  it("LUM-1015: onActivity runs before the chunk is parsed", async () => {
    const order: string[] = [];
    const stream = streamFrom([chunk(makeChunkObject("Hi")), chunk("[DONE]")]);

    await consumeChatStream(stream, {
      onActivity: () => order.push("activity"),
      onDelta: () => order.push("delta"),
    });

    expect(order.slice(0, 2)).toEqual(["activity", "delta"]);
  });
});

describe("web search on the stream (LUM-56)", () => {
  const withLumogis = (lumogis: object): object => ({
    id: "chatcmpl-lumogis",
    object: "chat.completion.chunk",
    created: 1,
    model: "m",
    choices: [{ index: 0, delta: {}, finish_reason: null }],
    lumogis,
  });

  it("accepts a web step and never treats it as answer text", async () => {
    const onStep = vi.fn();
    const onDelta = vi.fn();
    const step = { kind: "web", label: "Searched the web", query: "full moon", count: 2, ran: true };
    await consumeChatStream(streamFrom([chunk(withLumogis({ step })), chunk("[DONE]")]), { onDelta, onStep });
    expect(onStep).toHaveBeenCalledWith(step);
    expect(onDelta).not.toHaveBeenCalled();
  });

  it("still ignores a step of an unknown kind", async () => {
    const onStep = vi.fn();
    await consumeChatStream(streamFrom([chunk(withLumogis({ step: { kind: "other", label: "x" } })), chunk("[DONE]")]), {
      onDelta: () => {},
      onStep,
    });
    expect(onStep).not.toHaveBeenCalled();
  });

  it("parses lumogis.web_sources and drops entries that are not {url, title, host}", async () => {
    const onWebSources = vi.fn();
    const good = { url: "https://example.org/a", title: "A page", host: "example.org" };
    await consumeChatStream(
      streamFrom([chunk(withLumogis({ web_sources: [good, { url: 5 }, null, { title: "no url", host: "h" }] })), chunk("[DONE]")]),
      { onDelta: () => {}, onWebSources },
    );
    expect(onWebSources).toHaveBeenCalledTimes(1);
    expect(onWebSources).toHaveBeenCalledWith([good]);
  });

  it("a stream without web_sources never calls the handler", async () => {
    const onWebSources = vi.fn();
    await consumeChatStream(streamFrom([chunk(makeChunkObject("hi")), chunk("[DONE]")]), { onDelta: () => {}, onWebSources });
    expect(onWebSources).not.toHaveBeenCalled();
  });
});

describe("consumeChatStream — the reminder card (LUM-1143)", () => {
  async function cards(reminder: unknown): Promise<unknown[]> {
    const onReminder = vi.fn();
    const stream = streamFrom([chunk({ ...makeChunkObject("", { role: "assistant" }), lumogis: { reminder } }), chunk("[DONE]")]);
    await consumeChatStream(stream, { onDelta: vi.fn(), onReminder });
    return onReminder.mock.calls.map((c) => c[0] as unknown);
  }

  it("reports a card it can show and ignores anything else", async () => {
    expect(await cards({ kind: "list" })).toEqual([{ kind: "list" }]);
    expect(await cards({ kind: "draft", id: "x" })).toEqual([]);
    expect(await cards({ kind: "other" })).toEqual([]);
  });
});

describe("consumeChatStream — the prepared card (LUM-1212)", () => {
  async function cards(proposal: unknown): Promise<unknown[]> {
    const onProposal = vi.fn();
    const stream = streamFrom([chunk({ ...makeChunkObject(""), lumogis: { proposal } }), chunk("[DONE]")]);
    await consumeChatStream(stream, { onDelta: vi.fn(), onProposal });
    return onProposal.mock.calls.map((c) => c[0] as unknown);
  }
  const source = { kind: "document", title: "Letter.pdf" };

  it("reports a card it can show and ignores anything else", async () => {
    const list = { kind: "list", source, state: "open", list_id: null, lists: [{ id: "a", name: "Shopping" }], items: ["milk"], left_out: [] };
    const note = { kind: "note", source, state: "done", id: "x", title: "T", text: "B", lines_dropped: 0 };
    expect(await cards(list)).toEqual([list]);
    expect(await cards(note)).toEqual([note]);
    // Everything may be there already: Core sends that card on purpose.
    const unsure = { ...list, items: [], maybe: ["milk"] };
    expect(await cards(unsure)).toEqual([unsure]);
    const automation = {
      kind: "automation",
      source: { kind: "message", title: "" },
      state: "open",
      id: "x",
      automation: { start: { kind: "time", at: "23:00" }, weekdays: [], actions: [] },
      lines: { when: "Every day at 23:00", does: ["Turn off Kitchen light"] },
    };
    expect(await cards(automation)).toEqual([automation]);
    for (const bad of [
      { ...automation, lines: { when: "x", does: [] } },
      { ...automation, lines: undefined },
      { ...automation, automation: { start: null, weekdays: [], actions: [] } },
      { ...automation, id: undefined },
      { ...list, items: [] },
      { ...list, items: [], maybe: [] },
      { ...list, maybe: "milk" },
      { ...note, text: undefined },
      { ...note, source: undefined },
      { ...note, state: "declined" },
      { kind: "reminder", source, state: "open", draft: { kind: "list" } },
      { kind: "email", source, state: "open" },
    ]) {
      expect(await cards(bad)).toEqual([]);
    }
  });
});
