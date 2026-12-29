// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// An automation Lumogis prepared (ADR 454): when and what, in Core's words. Nothing is saved
// before the press, which sends back what was shown; the card's id makes a second press safe.

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

import type { ChatProposal } from "../../api/chat";
import { ApiError } from "../../api/client";
import { saveAutomation } from "../../api/houseAutomations";
import { useAuth } from "../../auth/AuthProvider";
import * as copy from "../../copy/proposals";

type Proposal = Extract<ChatProposal, { kind: "automation" }>;

function errorText(err: unknown): string {
  if (!(err instanceof ApiError)) return copy.AUTOMATION_NOT_SAVED;
  if (err.status === 422) return copy.AUTOMATION_BAD_REQUEST;
  const code = err.status === 429 ? "rate_limited" : (err.code ?? "");
  return copy.AUTOMATION_ERRORS[code] ?? copy.AUTOMATION_NOT_SAVED;
}

export function AutomationProposal({
  proposal,
  onDone,
  onNo,
}: {
  proposal: Proposal;
  onDone: () => void;
  onNo: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function save(): Promise<void> {
    setBusy(true);
    setError("");
    try {
      await saveAutomation(client, { id: proposal.id, automation: proposal.automation, lines: proposal.lines });
      setSaved(true);
      onDone();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="mt-1 w-full max-w-lg" data-testid="proposal-automation">
      <CardContent className="flex flex-col gap-2">
        <p className="m-0 break-words font-medium">{proposal.lines.when}</p>
        <ul className="m-0 flex list-none flex-col gap-1 p-0">
          {proposal.lines.does.map((line, i) => (
            <li key={i} className="break-words">
              {line}
            </li>
          ))}
        </ul>
        {error ? (
          <p role="alert" className="m-0 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {saved ? (
          <p role="status" className="m-0 text-sm">
            {copy.AUTOMATION_SAVED}
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button type="button" disabled={busy} onClick={() => void save()}>
              {copy.SAVE_AUTOMATION}
            </Button>
            <Button type="button" variant="ghost" disabled={busy} onClick={onNo}>
              {copy.NO}
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
