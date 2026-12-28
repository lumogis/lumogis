// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — what takes the place of the undo banner after a move: Undo, and the
// question whether to do the same with other mail from that sender. No rule is made and
// no older mail moves before the user's yes.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

import {
  getMailLike,
  makeMoveRule,
  moveFailure,
  moveMail,
  undoStep,
  type LikeBy,
  type LikeResult,
} from "../../api/emailMoves";
import { ApiError } from "../../api/client";
import type { RuleItem } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";
import { futureMailSentence, keptSentence, mails } from "./moveWords";
import { OlderMailList } from "./OlderMailList";
import { reveal } from "./reveal";
import { RuleQuestion } from "./RuleQuestion";

export interface MoveOfferProps {
  /** One per mailbox, and per part of a large selection. */
  steps: number[];
  moved: number;
  /** Mails that can't be moved. */
  skipped: number;
  /** The name of the place moved to. */
  toName: string;
  to: string;
  nameOf: (slug: string) => string;
  /** One step holding all of the move: only then is there an offer. */
  offer: boolean;
  onChanged: () => void;
  onClose: () => void;
}

export function MoveOffer({
  steps,
  moved,
  skipped,
  toName,
  to,
  nameOf,
  offer,
  onChanged,
  onClose,
}: MoveOfferProps): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [by, setBy] = useState<LikeBy>("sender");
  const [answered, setAnswered] = useState(false);
  const [done, setDone] = useState<string[]>([]);
  const [olderSteps, setOlderSteps] = useState<number[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [undone, setUndone] = useState<{
    undone: number;
    kept: number;
    rules: RuleItem[];
    already: boolean;
  } | null>(null);
  // Older mail or a rule is on its way: an Undo now would miss it.
  const [writing, setWriting] = useState(false);
  const write = async (request: () => Promise<void>) => {
    setWriting(true);
    try {
      await request();
    } finally {
      setWriting(false);
    }
  };

  const like = (kind: LikeBy) => ({
    queryKey: ["email", "moves", steps[0], "like", kind],
    queryFn: () => getMailLike(client, steps[0], kind),
    // It asks the mailbox; once per offer is enough.
    staleTime: Infinity,
  });
  const askable = offer && !answered && undone === null;
  const firstQ = useQuery({ ...like("sender"), enabled: askable });
  const domainQ = useQuery({ ...like("domain"), enabled: askable && by === "domain" });
  const first = firstQ.data;
  const data = by === "domain" ? domainQ.data : first;
  // Whether there is something to offer is decided by the sender, so that the way back
  // stays when the company has nothing more.
  const offered = askable && !!first?.sender && (first.future || first.mails.length > 0);

  const undoM = useMutation({
    mutationFn: async () => {
      let back = 0;
      let kept = 0;
      let already = false;
      const rules = new Map<string, RuleItem>();
      for (const id of [...olderSteps, ...steps]) {
        try {
          const res = await undoStep(client, id);
          back += res.undone;
          kept += res.kept;
          for (const r of res.rules) rules.set(r.rule_id, r);
        } catch (err) {
          // Undone elsewhere already, on the Recently sorted page or another device.
          if (!(err instanceof ApiError && err.code === "already_undone")) throw err;
          already = true;
        }
      }
      return { undone: back, kept, rules: [...rules.values()], already };
    },
    onSuccess: (res) => {
      setError(null);
      setUndone(res);
    },
    onError: (err) => setError(moveFailure(err, "Couldn't undo. Try again.")),
    onSettled: onChanged,
  });

  const count = moved === 1 ? "Moved" : `Moved ${mails(moved)}`;
  const skippedText = skipped > 0 ? `${mails(skipped)} couldn't be moved.` : "";
  const headline =
    moved === 0 ? skippedText || "Nothing to move." : `${count} to ${toName}. ${skippedText}`.trim();

  let undoneText = "";
  if (undone) {
    if (undone.undone > 0) undoneText = "Undone.";
    else if (undone.kept > 0) undoneText = "Nothing was undone.";
    else if (undone.already) undoneText = "This was already undone.";
    else undoneText = "Nothing was undone. There was nothing left to put back.";
  }

  return (
    <div
      ref={reveal}
      tabIndex={-1}
      className="flex flex-col gap-2 rounded-lg border bg-muted/50 px-3 py-2 text-sm"
      role="region"
      aria-label="Moved mail"
      data-testid="move-offer"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span role="status">{undone ? undoneText : headline}</span>
        {undone === null && moved > 0 ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={undoM.isPending || writing}
            onClick={() => undoM.mutate()}
          >
            Undo
          </Button>
        ) : null}
        <Button type="button" variant="ghost" size="icon-sm" aria-label="Dismiss" onClick={onClose}>
          ×
        </Button>
      </div>
      {undone && undone.kept > 0 ? (
        <p className="m-0">{keptSentence(undone.kept)}</p>
      ) : null}
      {undone?.rules.map((r) => (
        <RuleQuestion key={r.rule_id} rule={r} name={nameOf(r.category)} onChanged={onChanged} />
      ))}
      {undone === null
        ? done.map((line, i) => (
            <p key={i} className="m-0" role="status">
              {line}
            </p>
          ))
        : null}
      {error ? (
        <p className="m-0 text-destructive" role="alert">
          {error}
        </p>
      ) : null}
      {offered ? (
        data ? (
          <Offer
            key={by}
            like={data}
            by={by}
            domain={first.domain}
            sender={first.sender}
            moved={moved}
            toName={toName}
            onSwitch={() => setBy(by === "sender" ? "domain" : "sender")}
            onDecline={() => setAnswered(true)}
            onRule={() =>
              write(async () => {
                await makeMoveRule(client, steps[0], by);
                const from = by === "sender" ? first.sender : `everyone at ${first.domain}`;
                setDone((lines) => [...lines, futureMailSentence(from, toName)]);
                void queryClient.invalidateQueries({ queryKey: ["email-labels", "rules"] });
                onChanged();
              })
            }
            onOlder={(ids) =>
              write(async () => {
                const res = await moveMail(client, ids, to, steps[0]);
                setOlderSteps((s) => [...s, ...res.steps]);
                const line = [
                  res.moved > 0
                    ? `Moved ${res.moved} more ${res.moved === 1 ? "mail" : "mails"} to ${toName}.`
                    : "",
                  res.skipped.length > 0 ? `${mails(res.skipped.length)} couldn't be moved.` : "",
                ]
                  .filter(Boolean)
                  .join(" ");
                setDone((lines) => [...lines, line || "Nothing to move."]);
                // The mail just moved must not be offered again.
                const queryKey = ["email", "moves", steps[0], "like"];
                queryClient.removeQueries({ queryKey, type: "inactive" });
                void queryClient.invalidateQueries({ queryKey });
                onChanged();
              })
            }
            onFinished={() => setAnswered(true)}
          />
        ) : domainQ.isError ? (
          <p className="m-0">
            Couldn't look for more mail.{" "}
            <Button type="button" variant="link" size="sm" onClick={() => setBy("sender")}>
              Back
            </Button>
          </p>
        ) : (
          <p className="m-0 text-muted-foreground" role="status">
            Looking for more mail…
          </p>
        )
      ) : null}
    </div>
  );
}

/** The question and, when asked for, the list of older mail. */
function Offer({
  like,
  by,
  domain,
  sender,
  moved,
  toName,
  onSwitch,
  onDecline,
  onRule,
  onOlder,
  onFinished,
}: {
  like: LikeResult;
  by: LikeBy;
  domain: string | null;
  sender: string;
  moved: number;
  toName: string;
  onSwitch: () => void;
  onDecline: () => void;
  onRule: () => Promise<void>;
  onOlder: (ids: string[]) => Promise<void>;
  onFinished: () => void;
}): JSX.Element {
  const [future, setFuture] = useState(true);
  const [older, setOlder] = useState(false);
  // "yes": opened by Yes, so the question is answered; "show": only looking so far.
  const [list, setList] = useState<"yes" | "show" | null>(null);
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [movedOlder, setMovedOlder] = useState(false);
  const [ruled, setRuled] = useState(false);

  const olderMails = movedOlder ? [] : like.mails;
  const canRule = like.future && !ruled;
  const wantsRule = canRule && future;
  const wantsOlder = olderMails.length > 0 && older;
  const from = by === "sender" ? sender : `everyone at ${domain}`;

  const ruleM = useMutation({
    mutationFn: onRule,
    onSuccess: () => {
      setRuled(true);
      if (wantsOlder) setList("yes");
      else onFinished();
    },
  });
  const olderM = useMutation({
    mutationFn: onOlder,
    onSuccess: () => {
      // Opened by "Show them", the question about future mail is still open.
      if (list === "show" && canRule) {
        setMovedOlder(true);
        setList(null);
      } else onFinished();
    },
  });
  const failed = ruleM.error ?? olderM.error;
  const busy = ruleM.isPending || olderM.isPending;

  const n = olderMails.length;
  const olderLabel =
    n === 1 ? "The older mail too" : `The ${like.more ? "newest " : ""}${n} older mails too`;

  return (
    <div className="flex flex-col gap-2 border-t pt-2">
      {list === null ? (
        <>
          <p className="m-0 font-medium">Do the same with other mail from {from}?</p>
          {canRule ? (
            <Label>
              <Checkbox checked={future} onCheckedChange={(on: boolean) => setFuture(on)} />
              Future mail
            </Label>
          ) : null}
          {n > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              <Label>
                <Checkbox checked={older} onCheckedChange={(on: boolean) => setOlder(on)} />
                {olderLabel}
              </Label>
              <Button type="button" variant="ghost" size="sm" onClick={() => setList("show")}>
                Show them
              </Button>
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              disabled={ruleM.isPending || !(wantsRule || wantsOlder)}
              onClick={() => (wantsRule ? ruleM.mutate() : setList("yes"))}
            >
              Yes, do that
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onDecline}>
              {moved === 1 ? "Only this mail" : "Only these mails"}
            </Button>
          </div>
          {domain ? (
            <Button
              type="button"
              variant="link"
              size="sm"
              className="h-auto self-start whitespace-normal px-0 text-left"
              disabled={busy}
              onClick={onSwitch}
            >
              Change: {by === "sender" ? `everyone at ${domain}` : `only ${sender}`}
            </Button>
          ) : null}
        </>
      ) : (
        <OlderMailList
          heading={`Older mail from ${from} to move to ${toName}`}
          mails={olderMails}
          left={left}
          onLeftChange={setLeft}
          showFrom={by === "domain"}
          more={like.more}
          checked={like.checked}
          folder={like.folder}
          busy={olderM.isPending}
          onMove={(ids) => olderM.mutate(ids)}
          onNotNow={() => (list === "yes" ? onFinished() : setList(null))}
        />
      )}
      {failed ? (
        <p className="m-0 text-destructive" role="alert">
          {moveFailure(failed, "Couldn't save that. Try again.")}
        </p>
      ) : null}
    </div>
  );
}
