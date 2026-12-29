// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the pure rules for sending a turn in a saved chat (LUM-994):
// which message id the next send is "after", and which messages go on the wire.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import type { ConversationDetail, ConversationMessage } from "../../../src/api/conversations";
import {
  MAX_WIRE_MESSAGES,
  afterMessageIdFor,
  answerSearchedWeb,
  buildChatTurnBody,
  buildTemporaryTurnBody,
  buildWireMessages,
  classifySendFailure,
  isFinalStatus,
  neverSaved,
  regenerateTarget,
  savedAfterAll,
  visibleSavedRows,
  withSavedIds,
  type InFlightTurn,
} from "../../../src/features/chat/chatTurn";

function msg(
  seq: number,
  role: ConversationMessage["role"],
  content: string,
  status: ConversationMessage["status"] = "complete",
): ConversationMessage {
  return { message_id: `m${seq}`, seq, role, content, status, created_at: "2026-11-23T10:00:00Z", model: null };
}

function detail(messages: ConversationMessage[]): ConversationDetail {
  return {
    conversation_id: "c1",
    title: "t",
    summary: "",
    topics: [],
    entities: [],
    ended_at: "2026-11-23T10:00:00Z",
    scope: "personal",
    messages,
  };
}

function turn(over: Partial<InFlightTurn> = {}): InFlightTurn {
  return {
    userMessageId: "tu",
    assistantMessageId: "ta",
    question: "Q?",
    text: "A.",
    state: "complete",
    sources: [],
    createdAt: 1,
    ...over,
  };
}

describe("afterMessageIdFor", () => {
  it("is the in-flight turn's answer id when the page holds one that received its ids (send right after Stop, before the refetch lands)", () => {
    const d = detail([msg(1, "user", "a"), msg(2, "assistant", "b")]);
    expect(afterMessageIdFor(d, turn({ state: "aborted" }))).toBe("ta");
  });

  it("is the last message of the loaded detail by seq on a reloaded page", () => {
    // The array is not in seq order: the rule follows seq.
    const d = detail([msg(3, "assistant", "c"), msg(1, "user", "a"), msg(2, "user", "b")]);
    expect(afterMessageIdFor(d, null)).toBe("m3");
  });

  it("falls back to the detail when the in-flight turn never got ids", () => {
    const d = detail([msg(1, "user", "a"), msg(2, "assistant", "b")]);
    expect(afterMessageIdFor(d, turn({ assistantMessageId: null }))).toBe("m2");
  });

  it("is null for a chat the page has not saved: no detail, or one with no messages", () => {
    expect(afterMessageIdFor(undefined, null)).toBeNull();
    expect(afterMessageIdFor(detail([]), null)).toBeNull();
  });
});

describe("buildWireMessages", () => {
  it("sends the saved messages that finished and say something, then the question", () => {
    const d = detail([
      msg(1, "system", "Be brief."),
      msg(2, "user", "Hi"),
      msg(3, "assistant", "Hello"),
      msg(4, "user", "Again"),
      msg(5, "assistant", "", "error"),
      msg(6, "user", "Third"),
      msg(7, "assistant", "partial answer", "stopped"),
      msg(8, "user", "Fourth"),
      msg(9, "assistant", "   ", "complete"),
      msg(10, "assistant", "still going", "streaming"),
    ]);
    expect(buildWireMessages({ detail: d, turns: [], question: "Next?" })).toEqual([
      { role: "system", content: "Be brief." },
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
      { role: "user", content: "Again" },
      { role: "user", content: "Third" },
      { role: "user", content: "Fourth" },
      { role: "user", content: "Next?" },
    ]);
  });

  it("230 saved messages: the wire is exactly the last 200, ending with the question", () => {
    const many: ConversationMessage[] = [];
    for (let i = 1; i <= 230; i++) many.push(msg(i, i % 2 === 1 ? "user" : "assistant", `m${i}`));
    const wire = buildWireMessages({ detail: detail(many), turns: [], question: "the question" });
    expect(wire).toHaveLength(MAX_WIRE_MESSAGES);
    expect(wire[wire.length - 1]).toEqual({ role: "user", content: "the question" });
    // Dropped from the front: the oldest 31 of 231 are gone.
    expect(wire[0]).toEqual({ role: "assistant", content: "m32" });
  });

  it("takes a turn still in flight from the turn, not twice, and leaves out an answer that did not complete", () => {
    const d = detail([msg(1, "user", "Hi"), msg(2, "assistant", "Hello"), msg(3, "user", "Q?"), msg(4, "assistant", "", "streaming")]);
    const done = turn({ userMessageId: "m3", assistantMessageId: "m4", question: "Q?", text: "A.", state: "complete" });
    expect(buildWireMessages({ detail: d, turns: [done], question: "Next" })).toEqual([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
      { role: "user", content: "Q?" },
      { role: "assistant", content: "A." },
      { role: "user", content: "Next" },
    ]);
    const stopped = turn({ userMessageId: "m3", assistantMessageId: "m4", state: "aborted", text: "part" });
    expect(buildWireMessages({ detail: d, turns: [stopped], question: "Next" }).map((m) => m.content)).toEqual([
      "Hi",
      "Hello",
      "Q?",
      "Next",
    ]);
  });

  it("puts the seed first while nothing is saved, and not once the chat holds messages", () => {
    const seed = [{ role: "user" as const, content: "[Prior conversation context] ..." }];
    expect(buildWireMessages({ detail: undefined, turns: [], question: "Go on", seed })).toEqual([
      seed[0],
      { role: "user", content: "Go on" },
    ]);
    expect(buildWireMessages({ detail: detail([]), turns: [turn()], question: "Go on", seed }).map((m) => m.content)).toEqual([
      "[Prior conversation context] ...",
      "Q?",
      "A.",
      "Go on",
    ]);
    const saved = detail([msg(1, "user", "[Prior conversation context] ..."), msg(2, "user", "Q?")]);
    expect(buildWireMessages({ detail: saved, turns: [], question: "Go on", seed })).toEqual([
      { role: "user", content: "[Prior conversation context] ..." },
      { role: "user", content: "Q?" },
      { role: "user", content: "Go on" },
    ]);
  });
});

describe("buildWireMessages never sends thinking (LUM-1013, W18)", () => {
  it("sends a saved answer's content only, and an in-flight turn's text only", () => {
    const d = detail([
      msg(1, "user", "Hi"),
      {
        ...msg(2, "assistant", "Hello"),
        thinking: "SECRET-THINKING",
        steps: [{ kind: "documents", label: "Searched your documents", count: 2 }],
        model: "claude",
      },
    ]);
    const wire = buildWireMessages({
      detail: d,
      turns: [
        turn({
          userMessageId: "u9",
          assistantMessageId: "a9",
          question: "Q2",
          text: "A2",
          state: "complete",
          thinking: "MORE-SECRET-THINKING",
          steps: [{ kind: "tool", label: "Searched your files" }],
          model: "claude",
        }),
      ],
      question: "Next?",
    });
    expect(wire).toEqual([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
      { role: "user", content: "Q2" },
      { role: "assistant", content: "A2" },
      { role: "user", content: "Next?" },
    ]);
    for (const m of wire) expect(Object.keys(m).sort()).toEqual(["content", "role"]);
    expect(JSON.stringify(wire)).not.toMatch(/SECRET-THINKING/);
  });
});

describe("buildChatTurnBody and isFinalStatus", () => {
  it("carries the ids Core needs; after_message_id is present (null) even for a new chat", () => {
    const body = buildChatTurnBody({
      model: "llama",
      messages: [{ role: "user", content: "Hi" }],
      conversationId: "c",
      userMessageId: "u",
      afterMessageId: null,
    });
    expect(body).toEqual({
      model: "llama",
      messages: [{ role: "user", content: "Hi" }],
      stream: true,
      conversation_id: "c",
      user_message_id: "u",
      after_message_id: null,
    });
    expect(Object.keys(JSON.parse(JSON.stringify(body)))).toContain("after_message_id");
  });

  it("LUM-1017: attachment_ids is sent only when there are some", () => {
    const base = { model: "m", messages: [], conversationId: "c", userMessageId: "u", afterMessageId: "a" };
    expect(buildChatTurnBody(base)).not.toHaveProperty("attachment_ids");
    expect(buildChatTurnBody({ ...base, attachmentIds: [] })).not.toHaveProperty("attachment_ids");
    expect(buildChatTurnBody({ ...base, attachmentIds: ["a1", "a2"] }).attachment_ids).toEqual(["a1", "a2"]);
  });

  it("an answer is final unless Core is still writing it", () => {
    expect(["complete", "stopped", "error"].every((s) => isFinalStatus(s as never))).toBe(true);
    expect(isFinalStatus("streaming")).toBe(false);
  });
});


describe("replace rules (LUM-1015)", () => {
  const chat = detail([
    msg(1, "user", "q1"),
    msg(2, "assistant", "a1"),
    msg(3, "user", "q2"),
    msg(4, "assistant", "a2"),
  ]);

  it("buildWireMessages with replaces.seq keeps the rows before it and ignores in-flight turns", () => {
    const wire = buildWireMessages({
      detail: chat,
      turns: [turn({ userMessageId: "x", question: "ignored", text: "ignored", state: "complete" })],
      question: "q2 again",
      replaces: { seq: 3 },
    });
    expect(wire.map((m) => m.content)).toEqual(["q1", "a1", "q2 again"]);
  });

  it("buildChatTurnBody sends replaces_message_id only when given", () => {
    const base = { model: "m", messages: [], conversationId: "c", userMessageId: "u", afterMessageId: "a" };
    expect(buildChatTurnBody(base)).not.toHaveProperty("replaces_message_id");
    expect(buildChatTurnBody({ ...base, replacesMessageId: null })).not.toHaveProperty("replaces_message_id");
    expect(buildChatTurnBody({ ...base, replacesMessageId: "t" }).replaces_message_id).toBe("t");
  });

  it("visibleSavedRows hides the replaced rows while the replacing turn streams or holds ids, and not after it is dropped", () => {
    const replacing = turn({ replaces: { messageId: "m3", seq: 3 } });
    expect(visibleSavedRows(chat, [replacing]).map((m) => m.seq)).toEqual([1, 2]);
    const named = { ...replacing, state: "complete" as const, assistantMessageId: "new" };
    expect(visibleSavedRows(chat, [named]).map((m) => m.seq)).toEqual([1, 2]);
    expect(visibleSavedRows(chat, []).map((m) => m.seq)).toEqual([1, 2, 3, 4]);
    // A replacing turn that failed before streaming ended without ids hides nothing.
    expect(visibleSavedRows(chat, [{ ...replacing, state: "unsent", assistantMessageId: null }])).toHaveLength(4);
  });

  it("regenerateTarget is the last user row before the last assistant row, else null", () => {
    expect(regenerateTarget(chat.messages)?.message_id).toBe("m3");
    expect(regenerateTarget([msg(1, "user", "q")])).toBeNull();
    expect(regenerateTarget([])).toBeNull();
  });

  it("a saved complete answer that was cut off is still sent back to the model", () => {
    const cut = { ...msg(2, "assistant", "part"), cut_off: true };
    const wire = buildWireMessages({ detail: detail([msg(1, "user", "q"), cut]), turns: [], question: "Continue" });
    expect(wire.map((m) => m.content)).toEqual(["q", "part", "Continue"]);
  });

  it("classifySendFailure covers its four outcomes", () => {
    expect(classifySendFailure({ replacing: false, gotIds: true, status: null, error: null })).toBe("error-on-turn");
    expect(classifySendFailure({ replacing: true, gotIds: false, status: 503, error: "x" })).toBe("drop-and-refetch");
    expect(classifySendFailure({ replacing: true, gotIds: false, status: null, error: null })).toBe("drop-and-refetch");
    expect(classifySendFailure({ replacing: false, gotIds: false, status: 404, error: "conversation_not_found" })).toBe("new-chat");
    expect(classifySendFailure({ replacing: false, gotIds: false, status: 503, error: "x" })).toBe("unsent");
    expect(classifySendFailure({ replacing: false, gotIds: false, status: null, error: null })).toBe("unsent");
  });
});

describe("LUM-1014", () => {
  it("buildTemporaryTurnBody has exactly messages, model and stream", () => {
    const body = buildTemporaryTurnBody({ model: "m", messages: [{ role: "user", content: "hi" }] });
    expect(Object.keys(body).sort()).toEqual(["messages", "model", "stream"]);
    expect(body.stream).toBe(true);
  });

  it("buildTemporaryTurnBody always says whether a history comes from home", () => {
    const messages = [
      { role: "user" as const, content: "hi" },
      { role: "assistant" as const, content: "Hello" },
      { role: "user" as const, content: "and?" },
    ];
    expect(buildTemporaryTurnBody({ model: "m", messages }).history_from_home).toBe(false);
    expect(buildTemporaryTurnBody({ model: "m", messages, historyFromHome: true }).history_from_home).toBe(true);
  });

  it("buildWireMessages over a shown path with a replace drops the target and later rows only", () => {
    // The shown path of a chat that has other versions: seq rises along it, with gaps.
    const d = detail([msg(1, "user", "q1"), msg(2, "assistant", "a1"), msg(5, "user", "q2b"), msg(6, "assistant", "a2b")]);
    expect(buildWireMessages({ detail: d, turns: [], question: "q2c", replaces: { seq: 5 } })).toEqual([
      { role: "user", content: "q1" },
      { role: "assistant", content: "a1" },
      { role: "user", content: "q2c" },
    ]);
    expect(afterMessageIdFor(d, null)).toBe("m6"); // the newest on the shown path
  });
});

describe("web search in the turn body (LUM-56)", () => {
  const base = { model: "m", messages: [], conversationId: "c", userMessageId: "u", afterMessageId: "a" };

  it("web_search is sent only when true", () => {
    expect(buildChatTurnBody({ ...base, webSearch: true }).web_search).toBe(true);
    expect(buildChatTurnBody({ ...base, webSearch: false })).not.toHaveProperty("web_search");
    expect(buildChatTurnBody(base)).not.toHaveProperty("web_search");
  });

  it("stay_home is sent only when true", () => {
    expect(buildChatTurnBody({ ...base, stayHome: true }).stay_home).toBe(true);
    expect(buildChatTurnBody({ ...base, stayHome: false })).not.toHaveProperty("stay_home");
    expect(buildChatTurnBody(base)).not.toHaveProperty("stay_home");
  });

  it("the default body keys equal the pinned fixture", () => {
    const fixture = JSON.parse(readFileSync(resolve(__dirname, "../../fixtures/chat-turn-body.json"), "utf8")) as Record<string, unknown>;
    const body = buildChatTurnBody({ ...base, model: "x" });
    expect(Object.keys(body).sort()).toEqual(Object.keys(fixture).sort());
  });

  it("answerSearchedWeb: the answer after the question has a web step", () => {
    const q = msg(1, "user", "q");
    const searched = { ...msg(2, "assistant", "a"), steps: [{ kind: "web" as const, label: "Searched the web", query: "x", count: 2 }] };
    const plain = { ...msg(2, "assistant", "a"), steps: [{ kind: "documents" as const, label: "Searched your documents", count: 1 }] };
    expect(answerSearchedWeb(detail([q, searched]), q)).toBe(true);
    expect(answerSearchedWeb(detail([q, plain]), q)).toBe(false);
    expect(answerSearchedWeb(detail([q, msg(2, "assistant", "a")]), q)).toBe(false);
    expect(answerSearchedWeb(detail([q]), q)).toBe(false);
    // LUM-1102: the saved-pages step is web text, not a search: Regenerate must not search.
    const pages = {
      ...msg(2, "assistant", "a"),
      steps: [{ kind: "web" as const, label: "Used pages saved in your notes", ran: true, count: 1 }],
    };
    expect(answerSearchedWeb(detail([q, pages]), q)).toBe(false);
  });
});

describe("a turn without Core's ids (LUM-1191)", () => {
  const stopped = (over: Partial<InFlightTurn> = {}): InFlightTurn =>
    turn({ userMessageId: "m1", assistantMessageId: null, state: "aborted", text: "", ...over });

  it("withSavedIds takes the answer row after the saved question", () => {
    const d = detail([msg(2, "assistant", "", "stopped"), msg(1, "user", "Q?")]);
    expect(withSavedIds([stopped()], d)[0]!.assistantMessageId).toBe("m2");
  });

  it("withSavedIds leaves an unsent or a streaming turn, and a question saved without an answer row", () => {
    const d = detail([msg(1, "user", "Q?"), msg(2, "assistant", "")]);
    for (const state of ["unsent", "streaming"] as const) {
      expect(withSavedIds([stopped({ state })], d)[0]!.assistantMessageId).toBeNull();
    }
    const noAnswer = detail([msg(1, "user", "Q?"), msg(2, "user", "Next")]);
    expect(withSavedIds([stopped()], noAnswer)[0]!.assistantMessageId).toBeNull();
  });

  it("withSavedIds returns the same array when nothing changes", () => {
    const turns = [stopped()];
    expect(withSavedIds(turns, undefined)).toBe(turns);
    expect(withSavedIds(turns, detail([msg(5, "user", "other")]))).toBe(turns);
  });

  it("savedAfterAll names the unsent turns whose question is saved", () => {
    const d = detail([msg(1, "user", "Q?")]);
    expect(savedAfterAll([stopped({ state: "unsent" })], d)).toEqual(["m1"]);
    expect(savedAfterAll([stopped({ state: "unsent", userMessageId: "x" })], d)).toEqual([]);
    expect(savedAfterAll([stopped()], d)).toEqual([]);
  });

  it("neverSaved names a stopped turn only when a later turn is saved and it is not", () => {
    const turns = [stopped({ userMessageId: "lost" }), stopped({ userMessageId: "m1" })];
    const d = detail([msg(1, "user", "Q?")]);
    expect(neverSaved(turns, d)).toEqual(["lost"]);
    expect(neverSaved([turns[0]!], d)).toEqual([]);
    expect(neverSaved(turns, detail([]))).toEqual([]);
    expect(neverSaved(turns, detail([msg(1, "user", "Q?"), { ...msg(2, "user", "L"), message_id: "lost" }]))).toEqual([]);
    // An earlier saved turn says nothing about a later one.
    expect(neverSaved([turns[1]!, turns[0]!], d)).toEqual([]);
  });
});
