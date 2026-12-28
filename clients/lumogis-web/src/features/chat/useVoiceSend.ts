// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — how a spoken question reaches the chat page's one `sendTurn`.
//
// `sendTurn` is a closure over the page's state. After an interrupt the voice loop sends the
// next question the moment the stopped turn reports its end, which happens in `sendTurn`'s
// `finally`, BEFORE React has re-rendered with `streaming === false`. So the send waits for
// the page to be idle (`whenIdle`, released by an effect after the commit), then reads the
// current `sendTurnRef` and the page's live `conversationId` / web-search state.

import { useCallback, useEffect, useRef, type MutableRefObject } from "react";

import type { ConversationDetail } from "@/api/conversations";
import { VOICE_SEND_FAILED_COPY } from "@/copy/voice";
import type { VoiceSendFn } from "@/features/voice/useVoiceMode";
import type { VoiceTurnSink } from "@/features/voice/voiceLoop";

/** What `sendTurn` takes from a voice send. */
export interface VoiceSendOptions {
  question: string;
  voice: VoiceTurnSink;
  freshDetail?: ConversationDetail;
  webSearch?: boolean;
}

export function useVoiceSend(args: {
  streaming: boolean;
  sendTurnRef: MutableRefObject<((opts: VoiceSendOptions) => Promise<void>) | null>;
  conversationId: string | undefined;
  webOn: boolean;
  /** The chat's identity: `conversationId ?? pendingId`. A change ends voice mode. */
  chatKey: string;
  refetchDetail: () => Promise<{ data?: ConversationDetail }>;
  closeVoice: () => void;
}): { voiceSend: VoiceSendFn } {
  const { streaming, sendTurnRef, chatKey } = args;
  const streamingRef = useRef(streaming);
  const waiters = useRef<(() => void)[]>([]);
  useEffect(() => {
    streamingRef.current = streaming;
    if (!streaming) {
      const w = waiters.current;
      waiters.current = [];
      w.forEach((f) => f());
    }
  }, [streaming]);
  const whenIdle = useCallback(
    (): Promise<void> =>
      streamingRef.current ? new Promise<void>((r) => waiters.current.push(r)) : Promise.resolve(),
    [],
  );

  // Assigned during render, beside `sendTurnRef`; read after `whenIdle()`, never from the
  // closure that built `voiceSend`.
  const voicePageRef = useRef({ conversationId: args.conversationId, webOn: args.webOn });
  voicePageRef.current = { conversationId: args.conversationId, webOn: args.webOn };
  const refetchRef = useRef(args.refetchDetail);
  refetchRef.current = args.refetchDetail;
  const closeRef = useRef(args.closeVoice);
  closeRef.current = args.closeVoice;

  // Another chat (one to another, a chat back to `/chat`, a new chat to a saved one) or an
  // unmount ends voice mode. A new chat's first id changes `conversationId`, not `chatKey`,
  // so adopting it keeps voice mode open.
  useEffect(
    () => () => {
      closeRef.current();
    },
    [chatKey],
  );

  const voiceSend: VoiceSendFn = useCallback(
    async (question, sink, { afterStop }) => {
      await whenIdle();
      if (sink.signal.aborted) return sink.onEnd("stopped");
      const live = voicePageRef.current;
      let fresh: ConversationDetail | undefined;
      if (afterStop && live.conversationId !== undefined) fresh = (await refetchRef.current()).data;
      if (sink.signal.aborted) return sink.onEnd("stopped");

      type Held = { outcome: "complete" | "stopped" | "error"; copy?: string; code?: string };
      const attempt = async (freshDetail: ConversationDetail | undefined): Promise<Held | null> => {
        let held: Held | null = null;
        // `sendTurn` ends the sink exactly once; this wrapper keeps it for `voiceSend` to judge.
        const wrapped: VoiceTurnSink = {
          signal: sink.signal,
          onDelta: sink.onDelta,
          onEnd: (outcome, copy, code) => {
            held = { outcome, copy, code };
          },
        };
        await sendTurnRef.current?.({
          question,
          voice: wrapped,
          ...(freshDetail ? { freshDetail } : {}),
          ...(live.webOn ? { webSearch: true } : {}),
        });
        return held;
      };

      let res = await attempt(fresh);
      if (res?.code === "stale_history") {
        // An aborted request's `begin_turn` can commit after our refetch: read again, once.
        await whenIdle();
        if (sink.signal.aborted) return sink.onEnd("stopped");
        fresh = (await refetchRef.current()).data;
        if (sink.signal.aborted) return sink.onEnd("stopped");
        res = await attempt(fresh);
        if (res?.code === "stale_history") res = { outcome: "error", copy: VOICE_SEND_FAILED_COPY };
      }
      if (res === null) sink.onEnd("error", VOICE_SEND_FAILED_COPY);
      else sink.onEnd(res.outcome, res.copy, res.code);
    },
    [sendTurnRef, whenIdle],
  );

  return { voiceSend };
}
