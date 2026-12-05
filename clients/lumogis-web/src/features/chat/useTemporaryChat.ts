// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A temporary chat's own turn machine (LUM-1014). Core is sent no `conversation_id`, so it
// saves nothing, and this hook keeps the thread in React state only: no query cache, no
// draft, no storage, no navigation. It exists because the saved-chat machine in `ChatPage`
// cannot carry an unsaved chat: its turns are kept only once Core has named their ids.
//
// What the thread holds after each event is the table in the plan (LUM-1014 § Temporary chat
// turn model). In short: a failed or stopped *replace* puts the earlier turns back exactly; a
// failed *new* question stays on screen as "not sent" with Retry; text already streamed is kept.

import { useCallback, useEffect, useRef, useState } from "react";

import type { MessageStep } from "../../api/chat";
import type { ApiClient } from "../../api/client";
import { describeError } from "../../copy/errors";
import { consumeChatStream } from "./ChatStream";
import {
  EMPTY_ANSWER_COPY,
  IDLE_TIMEOUT_COPY,
  STILL_WORKING_COPY,
  humaniseChatError,
  humaniseStreamError,
  readErrorDetail,
} from "./chatErrors";
import { buildTemporaryTurnBody, type InFlightTurn } from "./chatTurn";
import { ChatIdleTimeout, createStreamWatchdog } from "./streamWatchdog";
import { sourceItems } from "./sourceNames";
import { splitForReplace, wireHistory } from "./temporaryThread";
import { randomUuid } from "../../util/uuid";

export interface UseTemporaryChatArgs {
  client: ApiClient;
  model: string;
  /** An error line to show (or null to clear it). */
  onError(copy: string | null): void;
  /** Text to put back in the composer (a new question stopped or failed before anything came). */
  onRestoreComposer(text: string): void;
  /** Reopen the edit box (an edit failed or was stopped before anything came). */
  onReopenEdit(userMessageId: string, text: string): void;
  onAnnounce?(text: string): void;
}

export interface TemporaryChat {
  turns: InFlightTurn[];
  streaming: boolean;
  streamStatus: string | null;
  send(question: string): Promise<void>;
  regenerate(): Promise<void>;
  edit(userMessageId: string, question: string): Promise<void>;
  retry(): Promise<void>;
  stop(): void;
  /** Drop the thread and end any request (a fresh temporary chat). */
  reset(): void;
}


export function useTemporaryChat(args: UseTemporaryChatArgs): TemporaryChat {
  const { client } = args;
  const [turns, setTurnsState] = useState<InFlightTurn[]>([]);
  const turnsRef = useRef<InFlightTurn[]>([]);
  const [streaming, setStreaming] = useState(false);
  const streamingRef = useRef(false);
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // Bumped by `reset()`: a request that was running then must not put its thread back.
  const epochRef = useRef(0);
  // Always the newest arguments, so a long-running stream calls the current callbacks.
  const argsRef = useRef(args);
  argsRef.current = args;

  const setTurns = useCallback((next: InFlightTurn[]): void => {
    turnsRef.current = next;
    setTurnsState(next);
  }, []);
  const patch = useCallback((id: string, p: Partial<InFlightTurn>): void => {
    setTurns(turnsRef.current.map((t) => (t.userMessageId === id ? { ...t, ...p } : t)));
  }, [setTurns]);

  // Leaving the page drops the thread (it is only state) and aborts the request in flight.
  useEffect(
    () => () => {
      abortRef.current?.abort();
      abortRef.current = null;
    },
    [],
  );

  /**
   * Run one turn that follows `base`. `replaced` holds the turns this one replaces (an edit,
   * a regenerate, a retry): they come back untouched if nothing arrives.
   */
  const run = useCallback(
    async (question: string, base: InFlightTurn[], replaced: InFlightTurn[], editOf?: string): Promise<void> => {
      if (streamingRef.current) return;
      const a = argsRef.current;
      const replacing = replaced.length > 0;
      const userMessageId = randomUuid();
      const body = buildTemporaryTurnBody({
        model: a.model,
        messages: [...wireHistory(base), { role: "user", content: question }],
      });
      const turn: InFlightTurn = {
        userMessageId,
        assistantMessageId: null,
        question,
        text: "",
        state: "streaming",
        sources: [],
        createdAt: Date.now(),
        model: body.model,
      };
      setTurns([...base, turn]);
      a.onError(null);
      streamingRef.current = true;
      setStreaming(true);
      setStreamStatus(null);

      const epoch = epochRef.current;
      const discarded = (): boolean => epochRef.current !== epoch;
      const controller = new AbortController();
      abortRef.current = controller;
      const watchdog = createStreamWatchdog({
        onQuiet: () => setStreamStatus((cur) => cur ?? STILL_WORKING_COPY),
        onIdle: () => controller.abort(new ChatIdleTimeout()),
      });
      const idled = (): boolean => controller.signal.reason instanceof ChatIdleTimeout;
      let sawDelta = false;

      /** Nothing came: a replace puts the earlier turns back, a new question stays as "not sent". */
      const failBeforeAnswer = (copy: string | null): void => {
        if (discarded()) return;
        if (copy !== null) argsRef.current.onError(copy);
        if (replacing) {
          setTurns([...base, ...replaced]);
          if (editOf !== undefined) argsRef.current.onReopenEdit(editOf, question);
        } else {
          patch(userMessageId, { state: "unsent", errorDetail: copy ?? undefined });
        }
      };
      /** Text came, then the stream broke: keep what was written, with Retry. */
      const failAfterText = (copy: string): void => {
        if (discarded()) return;
        argsRef.current.onError(copy);
        patch(userMessageId, { state: "error", errorDetail: copy });
      };

      try {
        const res = await client.fetch("/api/v1/chat/completions", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
        watchdog.headers();
        if (!res.ok) {
          failBeforeAnswer(humaniseChatError(res.status, await readErrorDetail(res)));
          return;
        }
        let streamError: string | null = null;
        await consumeChatStream(res.body, {
          onActivity: () => watchdog.activity(),
          onContextCitations: (citations) => patch(userMessageId, { sources: sourceItems(citations) }),
          onStatus: (status) => setStreamStatus(status.message),
          onModel: (m: string) => patch(userMessageId, { model: m }),
          onThinking: (delta: string) => {
            watchdog.token();
            const cur = turnsRef.current.find((t) => t.userMessageId === userMessageId);
            patch(userMessageId, { thinking: (cur?.thinking ?? "") + delta });
          },
          onStep: (step: MessageStep) => {
            const cur = turnsRef.current.find((t) => t.userMessageId === userMessageId);
            patch(userMessageId, { steps: [...(cur?.steps ?? []), step] });
          },
          onDelta: (delta: string) => {
            if (!sawDelta) {
              // The answer has begun: what it replaces is gone for good.
              sawDelta = true;
              setStreamStatus(null);
            }
            watchdog.token();
            const cur = turnsRef.current.find((t) => t.userMessageId === userMessageId);
            patch(userMessageId, { text: (cur?.text ?? "") + delta });
          },
          onFinish: (reason) => {
            if (reason === "length") patch(userMessageId, { cutOff: true });
          },
          onError: (msg: string) => {
            streamError = msg;
          },
        });

        if (idled()) {
          if (sawDelta) failAfterText(IDLE_TIMEOUT_COPY);
          else failBeforeAnswer(IDLE_TIMEOUT_COPY);
          return;
        }
        if (controller.signal.aborted) {
          stopped(sawDelta);
          return;
        }
        if (streamError !== null) {
          const copy = humaniseStreamError(streamError);
          if (sawDelta) failAfterText(copy);
          else failBeforeAnswer(copy);
          return;
        }
        if (!sawDelta) {
          failBeforeAnswer(EMPTY_ANSWER_COPY);
          return;
        }
        patch(userMessageId, { state: "complete" });
        argsRef.current.onAnnounce?.("Lumogis answered");
      } catch (err) {
        if (idled()) {
          if (sawDelta) failAfterText(IDLE_TIMEOUT_COPY);
          else failBeforeAnswer(IDLE_TIMEOUT_COPY);
        } else if (controller.signal.aborted) {
          stopped(sawDelta);
        } else {
          const copy = describeError(err, { action: "send your message" }).message;
          if (sawDelta) failAfterText(copy);
          else failBeforeAnswer(copy);
        }
      } finally {
        watchdog.stop();
        if (abortRef.current === controller) abortRef.current = null;
        streamingRef.current = false;
        setStreaming(false);
        setStreamStatus(null);
      }

      /** Stop: after text the partial answer stays ("stopped"); before it, nothing changed. */
      function stopped(hadText: boolean): void {
        if (discarded()) return;
        argsRef.current.onAnnounce?.("Answer stopped");
        if (hadText) {
          patch(userMessageId, { state: "aborted" });
          return;
        }
        if (replacing) {
          setTurns([...base, ...replaced]);
          if (editOf !== undefined) argsRef.current.onReopenEdit(editOf, question);
        } else {
          setTurns(base);
          argsRef.current.onRestoreComposer(question);
        }
      }
    },
    [client, patch, setTurns],
  );

  // A question that was never sent is dropped by the next send, as in a saved chat.
  const send = useCallback(
    (question: string) =>
      run(
        question,
        turnsRef.current.filter((t) => t.state !== "unsent"),
        [],
      ),
    [run],
  );
  const regenerate = useCallback(async (): Promise<void> => {
    const all = turnsRef.current;
    const last = all[all.length - 1];
    if (last === undefined) return;
    await run(last.question, all.slice(0, -1), [last]);
  }, [run]);
  const retry = regenerate;
  const edit = useCallback(
    async (userMessageId: string, question: string): Promise<void> => {
      const { kept, replaced } = splitForReplace(turnsRef.current, userMessageId);
      if (replaced.length === 0) return;
      await run(question, kept, replaced, userMessageId);
    },
    [run],
  );
  const stop = useCallback((): void => {
    abortRef.current?.abort();
  }, []);

  const reset = useCallback((): void => {
    epochRef.current += 1;
    abortRef.current?.abort();
    setTurns([]);
  }, [setTurns]);

  return { turns, streaming, streamStatus, send, regenerate, edit, retry, stop, reset };
}
