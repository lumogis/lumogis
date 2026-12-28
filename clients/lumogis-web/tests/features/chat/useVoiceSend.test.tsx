// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — `useVoiceSend` without mounting the chat page: when voice mode closes, and how the
// next spoken question waits for the page to be idle.

import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useVoiceSend } from "../../../src/features/chat/useVoiceSend";
import type { VoiceTurnSink } from "../../../src/features/voice/voiceLoop";

function setup(initial: { chatKey: string; conversationId?: string; streaming?: boolean }) {
  const closeVoice = vi.fn();
  const sendTurn = vi.fn(async (o: { voice: VoiceTurnSink }) => {
    o.voice.onEnd("complete");
  });
  const sendTurnRef = { current: sendTurn as never };
  const props = { ...initial, streaming: initial.streaming ?? false };
  const hook = renderHook(
    (p: typeof props) =>
      useVoiceSend({
        streaming: p.streaming,
        sendTurnRef,
        conversationId: p.conversationId,
        webOn: false,
        chatKey: p.chatKey,
        refetchDetail: async () => ({ data: undefined }),
        closeVoice,
      }),
    { initialProps: props },
  );
  return { hook, closeVoice, sendTurn };
}

describe("useVoiceSend — closing on a chat change", () => {
  it("a new chat adopting its first id keeps voice mode open (chatKey does not change)", () => {
    const { hook, closeVoice } = setup({ chatKey: "pending-1" });
    hook.rerender({ chatKey: "pending-1", conversationId: "pending-1", streaming: false });
    expect(closeVoice).not.toHaveBeenCalled();
  });

  it.each([
    ["chat A to chat B", { chatKey: "A", conversationId: "A" }, { chatKey: "B", conversationId: "B" }],
    ["chat A back to /chat (a new pending id)", { chatKey: "A", conversationId: "A" }, { chatKey: "pending-2" }],
    ["a new chat to a different saved chat", { chatKey: "pending-1" }, { chatKey: "C", conversationId: "C" }],
  ])("%s closes it", (_name, from, to) => {
    const { hook, closeVoice } = setup(from);
    hook.rerender({ ...to, streaming: false });
    expect(closeVoice).toHaveBeenCalledTimes(1);
  });

  it("an unmount closes it", () => {
    const { hook, closeVoice } = setup({ chatKey: "A", conversationId: "A" });
    hook.unmount();
    expect(closeVoice).toHaveBeenCalledTimes(1);
  });
});

describe("useVoiceSend — waits for the page to be idle", () => {
  it("does not call sendTurn until the page has re-rendered with streaming false", async () => {
    const { hook, sendTurn } = setup({ chatKey: "A", conversationId: "A", streaming: true });
    const ends: string[] = [];
    const sink: VoiceTurnSink = {
      signal: new AbortController().signal,
      onDelta: () => undefined,
      onEnd: (o) => void ends.push(o),
    };
    let done = false;
    const p = hook.result.current.voiceSend("Next question", sink, { afterStop: false }).then(() => {
      done = true;
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(sendTurn).not.toHaveBeenCalled();
    hook.rerender({ chatKey: "A", conversationId: "A", streaming: false });
    await act(async () => {
      await p;
    });
    expect(done).toBe(true);
    expect(sendTurn).toHaveBeenCalledTimes(1);
    expect(ends).toEqual(["complete"]);
  });
});
