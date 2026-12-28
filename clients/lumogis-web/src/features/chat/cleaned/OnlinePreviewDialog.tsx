// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The panel before a question goes online (LUM-1127): the text with names and numbers hidden,
// which the member can change and then sends. Closing it sends nothing.
//
// Labels are buttons. Other words react to a tap too, but are no buttons: hundreds of tab stops
// would shut out the keyboard. "Hide another word" does the same for keyboard and screen reader.

import { LoaderCircle } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type MouseEvent } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ONLINE_CLEANED_DOCS_URL } from "@/copy/docLinks";
import { cn } from "@/lib/utils";

import type { ApprovedText, CleanedAsk, CleanedChoice, CleanedItem, CleanedPart } from "../../../api/cleanedChat";
import type { ApiClient } from "../../../api/client";
import { SUBSCRIPTION_NOTE, hiddenCount, leftOutLines, staysHomeSentence, worthAnotherTry } from "./cleanedWords";
import { hideItem, hideWord, isShownWord, leaveOut, pieces, putBack, showItem, shownWords } from "./previewText";
import { ExactMessage, SmallHeading, TEXT_BOX } from "./TextParts";
import { useCleanedPreview, type PreviewState } from "./useCleanedPreview";

export interface OnlinePreviewDialogProps {
  client: ApiClient;
  /** `null`: the first question of a chat that continues an earlier one, which stays home. */
  ask: CleanedAsk | null;
  modelName(id: string): string;
  /** The model is used through a subscription, so more than the text shown reaches it. */
  usesSubscription(id: string): boolean;
  /** Web search is on for this chat; it does not run for this question. */
  webSearchOn: boolean;
  online: boolean;
  onSend(approved: ApprovedText): void;
  /** Ask the same question at home; `null` when an answer from home is there already. */
  onAnswerAtHome: (() => void) | null;
  onClose(): void;
  /** An admin turned this way of asking off. */
  onSwitchedOff(): void;
}

export function OnlinePreviewDialog(props: OnlinePreviewDialogProps): JSX.Element {
  const { client, ask, modelName, usesSubscription, webSearchOn, online, onSend, onAnswerAtHome, onClose, onSwitchedOff } = props;
  const { state, change, keepForSending, again } = useCleanedPreview(client, ask, onSwitchedOff);
  // A word that was typed but not hidden yet: Send waits, or the word would go.
  const [word, setWord] = useState("");
  // Opens with the focus on the panel, not on the help link, its first button.
  const panel = (): HTMLElement | null => document.querySelector('[data-testid="online-preview"]');
  const waiting = word.trim() !== "";
  const ready = state.kind === "ready" ? state : null;
  const name = ready !== null ? modelName(ready.preview.model) : "The online model";

  const send = (): void => {
    if (ready === null || ready.busy || waiting || !online) return;
    keepForSending();
    onSend({ id: ready.preview.id, digest: ready.preview.digest, model: ready.preview.model });
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        initialFocus={panel}
        className="flex max-h-[calc(100%-2rem)] flex-col gap-4 overflow-y-auto sm:max-w-2xl"
        data-testid="online-preview"
      >
        <DialogHeader>
          <DialogTitle>{state.kind === "home" ? "This stays home" : "Check before it goes online"}</DialogTitle>
          <DialogDescription>
            {ready !== null
              ? `${name} gets this text, with names and numbers hidden. Tap a hidden word to show it, or any other word to hide it.`
              : "Nothing has been sent."}{" "}
            <a className="underline underline-offset-2" href={ONLINE_CLEANED_DOCS_URL} target="_blank" rel="noreferrer">
              What hiding can&apos;t do
            </a>
          </DialogDescription>
        </DialogHeader>

        {state.kind === "loading" ? (
          <p role="status" className="m-0 flex items-center gap-2">
            <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
            Hiding names and numbers. This can take a minute.
          </p>
        ) : null}
        {state.kind === "home" ? (
          <div role="status" className="flex flex-col gap-2" data-testid="stays-home">
            <p className="m-0">{staysHomeSentence(state.reason)}</p>
          </div>
        ) : null}
        {state.kind === "failed" ? (
          <p role="alert" className="m-0 text-destructive">
            {state.message}
          </p>
        ) : null}
        {ready !== null ? <ReadyText state={ready} subscription={usesSubscription(ready.preview.model)} webSearchOn={webSearchOn} change={change} word={word} setWord={setWord} /> : null}

        {ready !== null && !online ? (
          <p role="status" className="m-0">
            No connection. You can send this when it is back.
          </p>
        ) : null}

        <DialogFooter className="sticky -bottom-4 bg-muted max-sm:bottom-[calc(-1*max(1rem,env(safe-area-inset-bottom)))]">
          <Button type="button" variant="outline" className="pointer-coarse:h-[44px]" onClick={onClose}>
            {state.kind === "home" || state.kind === "failed" ? "Close" : "Cancel"}
          </Button>
          {state.kind === "failed" || (state.kind === "home" && worthAnotherTry(state.reason)) ? (
            <Button type="button" variant="outline" className="pointer-coarse:h-[44px]" onClick={again}>
              Try again
            </Button>
          ) : null}
          {(state.kind === "home" || state.kind === "failed") && onAnswerAtHome !== null ? (
            <Button type="button" className="pointer-coarse:h-[44px]" onClick={onAnswerAtHome}>
              Answer at home
            </Button>
          ) : null}
          {ready !== null ? (
            <Button type="button" className="pointer-coarse:h-[44px]" disabled={ready.busy || waiting || !online} onClick={send}>
              Send to {name}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ReadyText({
  state,
  subscription,
  webSearchOn,
  change,
  word,
  setWord,
}: {
  state: Extract<PreviewState, { kind: "ready" }>;
  subscription: boolean;
  webSearchOn: boolean;
  change(next: CleanedChoice): Promise<{ hidden_items: number } | null>;
  word: string;
  setWord(word: string): void;
}): JSX.Element {
  const { preview, choice, allParts, leftOut, busy, problem } = state;
  const [said, setSaid] = useState("");
  const fieldId = useId();
  const topRef = useRef<HTMLDivElement>(null);
  const shown = shownWords(preview.items);

  // The pressed label is gone after a change; the keyboard must not fall out of the panel.
  useEffect(() => {
    if (document.activeElement === null || document.activeElement === document.body) topRef.current?.focus();
  }, [preview]);

  const apply = async (next: CleanedChoice, what: string): Promise<boolean> => {
    if (busy || next === choice) return false;
    const after = await change(next);
    if (after === null) return false;
    setSaid(`${what} Now ${hiddenCount(after.hidden_items)}.`);
    return true;
  };
  const show = (i: CleanedItem): void => void apply(showItem(choice, i), `${i.value} will be sent.`);
  const onText = (e: MouseEvent<HTMLElement>): void => {
    const tapped = (e.target as HTMLElement).dataset.word;
    // Marking text to copy it is not a tap.
    if (tapped === undefined || (window.getSelection()?.toString() ?? "") !== "") return;
    void apply(hideWord(choice, tapped, preview.items), `${tapped} is hidden.`);
  };
  const onField = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    const w = word.trim();
    if (w === "") return;
    if (await apply(hideWord(choice, w, preview.items), `${w} is hidden.`)) setWord("");
  };

  const partText = (part: CleanedPart): JSX.Element => {
    const now = preview.parts.find((p) => p.id === part.id) ?? part;
    return (
      <div className={TEXT_BOX} onClick={onText} data-testid={`part-${part.id}`}>
        {pieces(now.text, preview.items).map((p, i) =>
          p.kind === "label" ? (
            <LabelInText key={i} item={p.item} onShow={() => show(p.item)} />
          ) : p.kind === "word" ? (
            <span
              key={i}
              data-word={p.text}
              className={cn("cursor-pointer rounded-sm hover:bg-muted", isShownWord(p.text, shown) && "underline decoration-2 underline-offset-4")}
            >
              {p.text}
            </span>
          ) : (
            p.text
          ),
        )}
      </div>
    );
  };

  /** Parts that are left out or put back together: one document, or the earlier messages. */
  const block = (title: string, parts: CleanedPart[], removable: boolean): JSX.Element | null => {
    if (parts.length === 0) return null;
    const ids = parts.map((p) => p.id);
    const out = ids.every((id) => choice.remove.includes(id));
    return (
      <section key={ids[0]} className="flex flex-col gap-2" aria-label={title}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <SmallHeading>{out ? `${title} (left out)` : title}</SmallHeading>
          {removable ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="pointer-coarse:h-[44px]"
              aria-label={out ? `Put back: ${title}` : `Leave out: ${title}`}
              onClick={() =>
                void apply(out ? putBack(choice, ids) : leaveOut(choice, ids), `${title} is ${out ? "back" : "left out"}.`)
              }
            >
              {out ? "Put back" : "Leave out"}
            </Button>
          ) : null}
        </div>
        {out
          ? null
          : parts.map((p) => (
              <div key={p.id} className="flex flex-col gap-1">
                {p.kind === "earlier" ? (
                  <span className="text-xs text-muted-foreground">{p.role === "user" ? "You" : "Answer"}</span>
                ) : null}
                {partText(p)}
              </div>
            ))}
      </section>
    );
  };

  const home = leftOutLines(leftOut);
  if (webSearchOn) home.push("The web is not searched for this question.");
  return (
    <div ref={topRef} tabIndex={-1} className="flex flex-col gap-4 outline-none" aria-busy={busy}>
      {block(
        "Your question",
        allParts.filter((p) => p.kind === "question"),
        false,
      )}
      {allParts.filter((p) => p.kind === "extract").map((p) => block(`From ${p.source ?? "a document"}`, [p], true))}
      {block(
        "Earlier in this chat",
        allParts.filter((p) => p.kind === "earlier"),
        true,
      )}

      {subscription ? <p className="m-0 text-muted-foreground">{SUBSCRIPTION_NOTE}</p> : null}

      <section className="flex flex-col gap-2" aria-label="Hidden words">
        <SmallHeading>
          <span data-testid="hidden-count">Hidden ({preview.hidden_items})</span>
        </SmallHeading>
        {preview.items.length === 0 ? (
          <p className="m-0 text-muted-foreground">Lumogis found no names or numbers. Read the text once more.</p>
        ) : (
          <ul className="m-0 flex list-none flex-col p-0">
            {preview.items.map((i) => (
              <li
                key={i.label}
                className="flex min-h-9 items-center justify-between gap-2 border-b border-border py-1 last:border-b-0"
                data-testid="hidden-item"
              >
                <span className="min-w-0 break-words">
                  <span className="font-medium">{i.value}</span>
                  <span className="text-muted-foreground">
                    {i.shown ? " will be sent" : ` is ${i.label}`}
                    {i.unsure && !i.shown ? ", hidden to be safe" : ""}
                  </span>
                </span>
                {i.can_show ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="shrink-0 pointer-coarse:h-[44px]"
                    aria-label={i.shown ? `Hide ${i.value} again` : `Show ${i.value}`}
                    onClick={() => (i.shown ? void apply(hideItem(choice, i), `${i.value} is hidden.`) : show(i))}
                  >
                    {i.shown ? "Hide again" : "Show"}
                  </Button>
                ) : (
                  <span className="shrink-0 text-xs text-muted-foreground">Always stays home</span>
                )}
              </li>
            ))}
          </ul>
        )}
        <form className="flex items-end gap-2" onSubmit={(e) => void onField(e)}>
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <label htmlFor={fieldId} className="text-xs text-muted-foreground">
              Hide another word
            </label>
            <Input
              id={fieldId}
              value={word}
              maxLength={200}
              autoComplete="off"
              aria-describedby={`${fieldId}-wait`}
              onChange={(e) => setWord(e.target.value)}
            />
          </div>
          <Button type="submit" variant="outline" className="pointer-coarse:h-[44px]">
            Hide
          </Button>
        </form>
        <p id={`${fieldId}-wait`} role="status" className="m-0 text-xs">
          {word.trim() !== "" ? "Press Hide, or clear the box, before you send." : ""}
        </p>
      </section>

      {problem !== null ? (
        <p role="alert" className="m-0 text-destructive">
          {problem}
        </p>
      ) : null}
      <p role="status" className="sr-only" data-testid="preview-said">
        {said}
      </p>

      {home.length > 0 ? (
        <section className="flex flex-col gap-1" aria-label="Stays home">
          <SmallHeading>Stays home</SmallHeading>
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-muted-foreground" data-testid="left-out">
            {home.map((line) => (
              <li key={line} className="break-words">
                {line}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <ExactMessage system={preview.system} text={preview.text} />
    </div>
  );
}

function LabelInText({ item, onShow }: { item: CleanedItem; onShow(): void }): JSX.Element {
  const look = "rounded-md bg-accent/15 px-1 font-medium text-foreground";
  if (!item.can_show) {
    return (
      <span className={look} title={item.value}>
        {item.label}
      </span>
    );
  }
  return (
    <Button
      type="button"
      variant="ghost"
      className={cn(look, "inline h-auto align-baseline text-[length:inherit] leading-[inherit] whitespace-normal pointer-coarse:py-1")}
      title={item.value}
      aria-label={`${item.label} stands for ${item.value}. Show it`}
      onClick={(e) => {
        e.stopPropagation();
        onShow();
      }}
    >
      {item.label}
    </Button>
  );
}
