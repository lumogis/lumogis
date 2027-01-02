// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Items Lumogis prepared for a shared list (LUM-1212): each with a tick box, sent one at a
// time after the press, with the same words for a failure as the Lists page.

import { useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

import type { ChatProposal } from "../../api/chat";
import { ApiError } from "../../api/client";
import { addListItem } from "../../api/lists";
import { useAuth } from "../../auth/AuthProvider";
import { NETWORK_ERROR_COPY } from "../../copy/errors";
import * as copy from "../../copy/proposals";
import { CHANGE_FAILED, LIST_ERRORS } from "../lists/listsCopy";
import { SourceName } from "./ProposalSourceName";

type Proposal = Extract<ChatProposal, { kind: "list" }>;

interface Outcome {
  state: "added" | "already" | "unknown" | "failed";
  why?: string;
}

const sent = (o: Outcome | undefined): boolean => o?.state === "added" || o?.state === "already";

function outcomeWords(o: Outcome): string {
  if (o.state === "added") return copy.ADDED;
  if (o.state === "already") return copy.ALREADY_THERE;
  if (o.state === "unknown") return copy.MAY_BE_THERE;
  return o.why ?? CHANGE_FAILED;
}

export function ListProposal({
  proposal,
  onSending,
  onDone,
  onNo,
}: {
  proposal: Proposal;
  onSending: () => void;
  /** Every ticked item was taken. */
  onDone: () => void;
  onNo: () => void;
}): JSX.Element {
  const id = useId();
  const { client } = useAuth();
  const queryClient = useQueryClient();
  // What may be there already comes after the items, unticked.
  const items = [...proposal.items, ...(proposal.maybe ?? [])];
  const [ticked, setTicked] = useState<boolean[]>(() => items.map((_, i) => i < proposal.items.length));
  const [outcomes, setOutcomes] = useState<Record<number, Outcome>>({});
  const [picked, setPicked] = useState(proposal.list_id ?? (proposal.lists.length === 1 ? proposal.lists[0]!.id : ""));
  const [busy, setBusy] = useState(false);
  const [finished, setFinished] = useState(false);
  const listName = proposal.lists.find((l) => l.id === picked)?.name ?? null;
  const chosen = items.map((_, i) => i).filter((i) => ticked[i] && !sent(outcomes[i]));
  const started = Object.keys(outcomes).length > 0;
  const failed = Object.values(outcomes).some((o) => o.state === "failed");

  async function add(): Promise<void> {
    setBusy(true);
    onSending();
    let allTaken = true;
    for (const i of chosen) {
      let outcome: Outcome;
      try {
        const res = await addListItem(client, picked, items[i]!);
        outcome = { state: res.result === "already_there" ? "already" : "added" };
      } catch (err) {
        allTaken = false;
        const code = err instanceof ApiError ? err.code : undefined;
        if (code === "list_write_unknown") {
          // It may be there: unticked, so that a second press does not add it twice.
          outcome = { state: "unknown" };
          setTicked((t) => t.map((on, j) => (j === i ? false : on)));
        } else {
          outcome = {
            state: "failed",
            why: err instanceof TypeError ? NETWORK_ERROR_COPY : (LIST_ERRORS[code ?? ""] ?? CHANGE_FAILED),
          };
        }
      }
      setOutcomes((o) => ({ ...o, [i]: outcome }));
    }
    setBusy(false);
    void queryClient.invalidateQueries({ queryKey: ["lists"] });
    if (allTaken) {
      setFinished(true);
      onDone();
    }
  }

  return (
    <Card className="mt-1 w-full max-w-lg" data-testid="proposal-list">
      <CardContent className="flex flex-col gap-2">
        {proposal.lists.length > 1 && proposal.list_id === null ? (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-list`}>{copy.WHICH_LIST}</Label>
            <Select value={picked} disabled={busy || started} onValueChange={(v) => v && setPicked(String(v))}>
              <SelectTrigger id={`${id}-list`} className="w-full">
                <SelectValue>{() => listName ?? copy.PICK_A_LIST}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {proposal.lists.map((l) => (
                  <SelectItem key={l.id} value={l.id}>
                    {l.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        ) : (
          <p className="m-0 text-sm font-medium break-words">{listName}</p>
        )}
        <ul role="list" className="m-0 list-none p-0">
          {items.map((item, i) => {
            const outcome = outcomes[i];
            return (
              <li key={`${i}:${item}`}>
                <label className="flex min-h-11 items-center gap-3 py-1 text-sm">
                  <Checkbox
                    checked={sent(outcome) || ticked[i]}
                    disabled={busy || finished || sent(outcome)}
                    onCheckedChange={(on) => setTicked((t) => t.map((was, j) => (j === i ? on === true : was)))}
                  />
                  <span className="min-w-0 break-words">{item}</span>
                  {i >= proposal.items.length ? <span className="text-muted-foreground">{copy.MAYBE_THERE}</span> : null}
                </label>
                {outcome ? (
                  <p
                    role={outcome.state === "failed" ? "alert" : "status"}
                    className={`m-0 pl-7 text-sm ${outcome.state === "failed" ? "text-destructive" : "text-muted-foreground"}`}
                  >
                    {outcomeWords(outcome)}
                  </p>
                ) : null}
              </li>
            );
          })}
        </ul>
        {proposal.left_out.length > 0 ? (
          <p className="m-0 text-sm break-words text-muted-foreground">{copy.LEFT_OUT(proposal.left_out)}</p>
        ) : null}
        <p className="m-0 text-sm break-words text-muted-foreground">
          {copy.CHECK_AGAINST} <SourceName source={proposal.source} />. {copy.SOMETHING_MISSING}
        </p>
        {finished ? (
          <p className="m-0 text-sm" role="status">
            {copy.LIST_DONE(listName ?? copy.YOUR_LIST)}. <Link to="/lists">{copy.SEE_LISTS}</Link>
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">
            {started && chosen.length === 0 ? null : (
              <Button type="button" disabled={busy || picked === "" || chosen.length === 0} onClick={() => void add()}>
                {failed && !busy ? copy.TRY_AGAIN : copy.ADD_ITEMS(chosen.length, listName)}
              </Button>
            )}
            {started || busy ? null : (
              <Button type="button" variant="ghost" onClick={onNo}>
                {copy.NO}
              </Button>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
