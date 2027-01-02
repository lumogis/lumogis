// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One open preview (LUM-1127): ask Core for it, change it one step at a time, give it back.
// Nothing here is kept: no query cache, no storage. The text on screen, its digest and the
// choices always come from the same answer of Core.

import { useCallback, useEffect, useRef, useState } from "react";

import {
  cancelCleaned,
  changeCleaned,
  prepareCleaned,
  type CleanedAsk,
  type CleanedChoice,
  type CleanedItem,
  type CleanedLeftOut,
  type CleanedPart,
  type CleanedPreview,
} from "../../../api/cleanedChat";
import type { ApiClient } from "../../../api/client";
import { describeError } from "../../../copy/errors";
import { staysHomeSentence, SWITCHED_OFF_COPY, TOO_OLD_COPY, type HomeReason } from "./cleanedWords";
import { NO_CHOICE } from "./previewText";

export type PreviewState =
  | { kind: "loading" }
  | { kind: "command" }
  | { kind: "home"; reason: HomeReason | null }
  | { kind: "failed"; message: string }
  | {
      kind: "ready";
      preview: CleanedPreview;
      choice: CleanedChoice;
      leftOut: CleanedLeftOut[];
      /** Every part of the first answer, so that one left out can be put back. */
      allParts: CleanedPart[];
      /** Its values, to read a part that was left out with what was shown since. */
      allItems: CleanedItem[];
      busy: boolean;
      /** Why the last change was not made. */
      problem: string | null;
    };

function failure(err: unknown): string {
  return describeError(err, {
    action: "prepare this question",
    codes: { privacy_mode_blocked: SWITCHED_OFF_COPY, not_found: SWITCHED_OFF_COPY },
    statuses: { 403: SWITCHED_OFF_COPY, 429: "That was a lot of questions at once. Try again in a minute." },
  }).message;
}

/** `ask: null` is a question that stays home for a reason the page knows itself. */
export function useCleanedPreview(client: ApiClient, ask: CleanedAsk | null, onSwitchedOff: () => void) {
  const [state, setState] = useState<PreviewState>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const askRef = useRef(ask);
  const switchedOffRef = useRef(onSwitchedOff);
  switchedOffRef.current = onSwitchedOff;
  const openId = useRef<string | null>(null);
  const changing = useRef(false);

  const giveBack = useCallback((): void => {
    const id = openId.current;
    openId.current = null;
    // Core forgets it by itself after half an hour, so a failure here needs no words.
    if (id !== null) void cancelCleaned(client, id).catch(() => undefined);
  }, [client]);

  useEffect(() => {
    const question = askRef.current;
    if (question === null) {
      setState({ kind: "home", reason: "continued" });
      return;
    }
    const controller = new AbortController();
    setState({ kind: "loading" });
    prepareCleaned(client, question, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) {
          if (res.preview) void cancelCleaned(client, res.preview.id).catch(() => undefined);
          return;
        }
        if (res.state === "core_command") {
          setState({ kind: "command" });
          return;
        }
        if (res.state !== "ready" || res.preview === null) {
          setState({ kind: "home", reason: res.reason });
          return;
        }
        openId.current = res.preview.id;
        setState({
          kind: "ready",
          preview: res.preview,
          choice: NO_CHOICE,
          leftOut: res.left_out,
          allParts: res.preview.parts,
          allItems: res.preview.items,
          busy: false,
          problem: null,
        });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message = failure(err);
        if (message === SWITCHED_OFF_COPY) switchedOffRef.current();
        setState({ kind: "failed", message });
      });
    return () => {
      controller.abort();
      giveBack();
    };
  }, [client, attempt, giveBack]);

  /** Resolves to the new preview, or `null` when nothing changed. One change at a time. */
  const change = useCallback(
    async (next: CleanedChoice): Promise<CleanedPreview | null> => {
      const id = openId.current;
      if (id === null || changing.current) return null;
      changing.current = true;
      const patch = (p: Partial<Extract<PreviewState, { kind: "ready" }>>): void =>
        setState((s) => (openId.current === id && s.kind === "ready" ? { ...s, ...p } : s));
      patch({ busy: true, problem: null });
      try {
        const res = await changeCleaned(client, id, next);
        if (res.state === "ready" && res.preview !== null) {
          patch({ busy: false, preview: res.preview, choice: next, leftOut: res.left_out });
          return res.preview;
        }
        patch({ busy: false, problem: staysHomeSentence(res.reason) });
      } catch (err) {
        const said = describeError(err, {
          action: "change this text",
          codes: {
            preview_not_found: TOO_OLD_COPY,
            unknown_word: "Lumogis couldn't find that word in the text.",
            cannot_show: "That one always stays home.",
          },
        });
        if (said.code === "preview_not_found" && openId.current === id) {
          openId.current = null;
          setState({ kind: "failed", message: said.message });
        } else patch({ busy: false, problem: said.message });
      } finally {
        changing.current = false;
      }
      return null;
    },
    [client],
  );

  /** The preview is on its way out: closing the panel must not cancel it. */
  const keepForSending = useCallback((): void => {
    openId.current = null;
  }, []);
  const again = useCallback((): void => setAttempt((n) => n + 1), []);
  return { state, change, keepForSending, again };
}
