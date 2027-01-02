// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A note Lumogis prepared (LUM-1212): changed here if need be, saved by the press with the
// card's id, so that pressing twice makes one note.

import { useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

import { createCapture, describeCaptureError } from "../../api/captures";
import type { ChatProposal } from "../../api/chat";
import { ApiError } from "../../api/client";
import { useAuth } from "../../auth/AuthProvider";
import * as copy from "../../copy/proposals";
import { NOTES_LIST_KEY } from "../capture/useNotesList";

type Proposal = Extract<ChatProposal, { kind: "note" }>;

export function NoteProposal({
  proposal,
  onDone,
  onNo,
}: {
  proposal: Proposal;
  onDone: () => void;
  onNo: () => void;
}): JSX.Element {
  const id = useId();
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [title, setTitle] = useState(proposal.title);
  const [text, setText] = useState(proposal.text);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState<{ captureId: string | null; conflict: boolean } | null>(null);

  async function save(event: FormEvent): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await createCapture(client, {
        client_id: proposal.id,
        destination: "personal",
        title: title.trim(),
        text,
      });
      setSaved({ captureId: res.capture_id, conflict: false });
      void queryClient.invalidateQueries({ queryKey: NOTES_LIST_KEY });
      onDone();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Saved under this id with other words. The id alone answers with the note, for the link.
        const there = await createCapture(client, { client_id: proposal.id, destination: "personal" }).catch(() => null);
        setSaved({ captureId: there?.capture_id ?? null, conflict: true });
        onDone();
      } else {
        setError(describeCaptureError(err, "save the note").message);
      }
    } finally {
      setBusy(false);
    }
  }

  const link = saved?.captureId ? (
    <Link to={`/capture/${encodeURIComponent(saved.captureId)}`}>{copy.OPEN_NOTE}</Link>
  ) : null;
  return (
    <Card className="mt-1 w-full max-w-lg" data-testid="proposal-note">
      <CardContent>
        <form onSubmit={(e) => void save(e)} className="flex flex-col gap-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-title`}>{copy.NOTE_TITLE}</Label>
            <Input
              id={`${id}-title`}
              value={title}
              maxLength={80}
              autoComplete="off"
              readOnly={busy || saved?.conflict === false}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-text`}>{copy.NOTE_TEXT}</Label>
            <Textarea
              id={`${id}-text`}
              value={text}
              maxLength={32000}
              readOnly={busy || saved?.conflict === false}
              onChange={(e) => setText(e.target.value)}
            />
          </div>
          {proposal.lines_dropped > 0 ? (
            <p className="m-0 text-sm text-muted-foreground">{copy.LINES_LEFT_OUT(proposal.lines_dropped)}</p>
          ) : null}
          {error ? (
            <p role="alert" className="m-0 text-sm text-destructive">
              {error}
            </p>
          ) : null}
          {saved ? (
            <p role="status" className="m-0 text-sm">
              {saved.conflict ? copy.NOTE_CONFLICT : copy.SAVED} {link}
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={busy || (!title.trim() && !text.trim())}>
                {copy.SAVE_NOTE}
              </Button>
              <Button type="button" variant="ghost" disabled={busy} onClick={onNo}>
                {copy.NO}
              </Button>
            </div>
          )}
        </form>
      </CardContent>
    </Card>
  );
}
