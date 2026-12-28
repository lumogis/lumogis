// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — "In your own words": type or say what you want. The text is read one
// sentence after the other, so the list fills while it works. Reading stores nothing.
import { useIsMutating } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

import { errorCodeOf } from "../../copy/errors";
import { readSentence } from "../../api/emailOwnWords";
import type { CategoryItem } from "../../api/meEmailLabels";
import { useShellState } from "../../api/meShell";
import { transcribeVoice } from "../../api/voice";
import { useAuth } from "../../auth/AuthProvider";
import { PageSection } from "../../components/page/PageSection";
import { VoiceDictationButton } from "../../components/VoiceDictationButton";
import { count } from "../email/moveWords";
import { OwnWordsList } from "./OwnWordsList";
import {
  addPlaces,
  MAX_SENTENCES,
  OWN_SAVE_KEY,
  splitSentences,
  type Draft,
} from "./sentences";

const MAX_TEXT = 2000;
const NO_MODEL = "This needs an AI model at home. You can still add labels and rules by hand.";

export function OwnWordsBox({ items }: { items: CategoryItem[] }): JSX.Element {
  const { client } = useAuth();
  const shell = useShellState();
  const [text, setText] = useState("");
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [notUnderstood, setNotUnderstood] = useState<{ sentence: string; exception: boolean }[]>([]);
  const [unread, setUnread] = useState<string[]>([]);
  const [progress, setProgress] = useState<{ at: number; of: number } | null>(null);
  const [done, setDone] = useState(0);
  const [message, setMessage] = useState<string | null>(null);
  const [dictating, setDictating] = useState(false);
  // Counts the reads: each starts without the last one's "Saved" and error.
  const [run, setRun] = useState(0);
  const saving = useIsMutating({ mutationKey: OWN_SAVE_KEY }) > 0;
  const stop = useRef<AbortController | null>(null);
  const result = useRef<HTMLDivElement>(null);
  const reading = progress !== null;

  useEffect(() => () => stop.current?.abort(), []);
  // The result takes the focus once it is complete.
  useEffect(() => {
    if (done === 0) return;
    // Not away from where the user has gone meanwhile.
    const at = document.activeElement;
    if (at && at !== document.body && !at.hasAttribute("data-read-control")) return;
    result.current?.focus({ preventScroll: true });
    // The top of a long list, not its middle.
    result.current?.scrollIntoView?.({ block: "nearest" });
  }, [done]);

  const read = async (sentences: string[]) => {
    const controller = new AbortController();
    stop.current = controller;
    setMessage(null);
    setRun((n) => n + 1);
    for (const [i, sentence] of sentences.entries()) {
      setProgress({ at: i + 1, of: sentences.length });
      try {
        const res = await readSentence(client, sentence, controller.signal);
        // Cancelled: nothing of this run is wanted any more.
        if (stop.current !== controller) return;
        if (controller.signal.aborted) throw new Error("stopped");
        const exception = res.note === "exception";
        if (res.places.length === 0) {
          setNotUnderstood((list) => [...list, { sentence, exception }]);
        } else {
          setDrafts((list) => addPlaces(list, res.places, sentence, exception));
        }
      } catch (err) {
        if (stop.current !== controller) return;
        const code = errorCodeOf(err);
        const limited = code === "rate_limited";
        // Nothing further can be read: list this sentence and the rest.
        if (controller.signal.aborted || code === "no_local_model" || limited) {
          setUnread((list) => [...list, ...sentences.slice(i)]);
          if (code === "no_local_model") setMessage(NO_MODEL);
          if (limited) setMessage("Too many at once. Wait a minute and try again.");
          break;
        }
        setUnread((list) => [...list, sentence]);
      }
    }
    setProgress(null);
    setDone((n) => n + 1);
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const sentences = splitSentences(text);
    if (sentences.length === 0) return;
    if (sentences.length > MAX_SENTENCES) {
      setMessage("Please do this in two parts.");
      return;
    }
    // The list is what the text in the box says.
    setDrafts([]);
    setNotUnderstood([]);
    setUnread([]);
    void read(sentences);
  };

  const summary = [
    drafts.length ? count(drafts.length, "label") : "",
    notUnderstood.length ? `${count(notUnderstood.length, "sentence")} not understood` : "",
    unread.length ? `${count(unread.length, "sentence")} not read` : "",
  ]
    .filter(Boolean)
    .join(", ");

  return (
    <PageSection
      title="In your own words"
      description="Say what you want, for example: Everything from the school goes into School."
    >
      <form className="flex flex-col gap-2" onSubmit={submit}>
        <Label htmlFor="own-words">What should go where?</Label>
        <Textarea
          id="own-words"
          maxLength={MAX_TEXT}
          rows={3}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="submit"
            data-read-control
            disabled={reading || dictating || saving || !text.trim()}
          >
            Read it
          </Button>
          {reading ? (
            <Button
              type="button"
              variant="outline"
              data-read-control
              onClick={() => stop.current?.abort()}
            >
              Stop
            </Button>
          ) : null}
          {shell?.voice_available === true ? (
            <VoiceDictationButton
              transcribe={(blob) => transcribeVoice(client, blob).then((r) => r.text)}
              onBusyChange={setDictating}
              onTranscript={(said) =>
                setText((current) => (current ? `${current} ${said}` : said).slice(0, MAX_TEXT))
              }
            />
          ) : null}
        </div>
        <p role="status" className="m-0 text-sm text-muted-foreground empty:hidden">
          {progress
            ? `Reading sentence ${progress.at} of ${progress.of}…`
            : done > 0
              ? summary
              : ""}
        </p>
        {message ? (
          <p role="alert" className="m-0 text-sm">
            {message}
          </p>
        ) : null}
      </form>
      <div ref={result} tabIndex={-1} aria-label="What Lumogis read" role="region" className="mt-3">
        <OwnWordsList
          key={run}
          drafts={drafts}
          setDrafts={setDrafts}
          items={items}
          busy={reading}
          onCancel={() => {
            stop.current?.abort();
            stop.current = null;
            setProgress(null);
            setDrafts([]);
            setNotUnderstood([]);
            setUnread([]);
            setMessage(null);
            setDone(0);
          }}
          onSaved={() => setText("")}
        >
          {notUnderstood.length > 0 ? (
            <div>
              <p className="m-0 font-medium">Lumogis couldn't turn this into a rule:</p>
              <ul className="m-0 pl-5">
                {notUnderstood.map((n, i) => (
                  <li key={i} className="break-words [overflow-wrap:anywhere]">
                    {n.sentence}
                    {n.exception ? (
                      <span className="block text-muted-foreground">
                        Lumogis can't do exceptions yet. Check this one.
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {unread.length > 0 ? (
            <ul role="list" className="m-0 flex list-none flex-col gap-1 p-0">
              {unread.map((sentence, i) => (
                <li key={i} className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0 break-words [overflow-wrap:anywhere]">
                    {sentence}
                    <span className="block text-muted-foreground">
                      This couldn't be read, try again.
                    </span>
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    data-read-control
                    disabled={reading || saving}
                    aria-label={`Try again: ${sentence}`}
                    onClick={() => {
                      setUnread((list) => list.filter((_, n) => n !== i));
                      void read([sentence]);
                    }}
                  >
                    Try again
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </OwnWordsList>
      </div>
    </PageSection>
  );
}
