// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The card under Core's answer about reminders in chat (LUM-1143). A draft is not set until
// the member presses Set reminder; the list is the same rows as on the page.

import { useState } from "react";
import { Link } from "react-router-dom";

import { RowList } from "@/components/page/RowList";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

import type { ChatReminderCard } from "../../api/chat";
import { ApiError } from "../../api/client";
import { createReminder, useReminderMutation, useReminders, type ReminderDraft } from "../../api/reminders";
import { CannotRingAlert } from "./CannotRingAlert";
import { ReminderForm } from "./ReminderForm";
import { ReminderRow } from "./ReminderRow";
import { IN_THE_PAST, reminderErrorText } from "./reminderWords";

type Draft = Extract<ChatReminderCard, { kind: "draft" }>;

export function DraftCard({
  draft,
  onSet,
  onNo,
}: {
  draft: Draft;
  /** After the reminder was saved from this card. */
  onSet?: () => void;
  /** Adds a No button beside Set reminder. */
  onNo?: () => void;
}): JSX.Element {
  /** `null`: not changing; else why the form opened ("" for no refusal). */
  const [form, setForm] = useState<string | null>(draft.unsure ? "" : null);
  const [error, setError] = useState("");
  // Set on an earlier visit, or on another device: show it, so that no change is made to a
  // card whose save would be refused.
  const list = useReminders().data;
  const all = list ? [...list.due, ...list.coming_up, ...list.paused] : [];
  const create = useReminderMutation(async (client, chosen: ReminderDraft) => {
    const saved = await createReminder(client, draft.id, chosen, draft.timezone);
    onSet?.();
    return saved;
  });

  function setAsRead(): void {
    setError("");
    create.mutate(draft, {
      onError: (e) => {
        if (e instanceof ApiError && e.code === "in_the_past") setForm(IN_THE_PAST);
        else setError(reminderErrorText(e));
      },
    });
  }

  // The list read again turns the card into "Set.": say that the change was not taken.
  const refused = create.error instanceof ApiError && create.error.code === "already_saved" ? create.error : null;
  const saved = all.find((r) => r.id === draft.id) ?? create.data;
  let body: JSX.Element;
  if (saved) {
    body = (
      <>
        <p className="m-0 text-sm font-medium break-words">{saved.text}</p>
        <p className="m-0 text-sm" role="status">
          Set. {saved.when}
        </p>
        {refused ? (
          <p role="alert" className="m-0 text-sm text-destructive">
            {reminderErrorText(refused)}
          </p>
        ) : null}
        {list?.can_ring === false ? <CannotRingAlert /> : null}
        <p className="m-0 text-sm">
          <Link to="/reminders">Reminders</Link>
        </p>
      </>
    );
  } else if (form !== null) {
    body = (
      <>
        <ReminderForm
          initial={draft}
          initialError={form}
          submitLabel="Set reminder"
          onSubmit={(chosen) => create.mutateAsync(chosen)}
          onCancel={() => setForm(null)}
        />
        {onNo ? (
          <Button type="button" variant="ghost" className="self-start" disabled={create.isPending} onClick={onNo}>
            No
          </Button>
        ) : null}
      </>
    );
  } else {
    body = (
      <>
        <p className="m-0 text-sm font-medium break-words">{draft.text}</p>
        <p className="m-0 text-sm text-muted-foreground">{draft.when}</p>
        {error ? (
          <p role="alert" className="m-0 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <div className="mt-2 flex flex-wrap gap-2">
          <Button type="button" disabled={create.isPending} onClick={setAsRead}>
            Set reminder
          </Button>
          <Button type="button" variant="outline" disabled={create.isPending} onClick={() => setForm("")}>
            Change
          </Button>
          {onNo ? (
            <Button type="button" variant="ghost" disabled={create.isPending} onClick={onNo}>
              No
            </Button>
          ) : null}
        </div>
      </>
    );
  }
  return (
    <Card className="mt-1 w-full max-w-lg" data-testid="reminder-card">
      <CardContent className="flex flex-col gap-1">{body}</CardContent>
    </Card>
  );
}

function ListCard(): JSX.Element {
  const list = useReminders();
  const data = list.data;
  const all = data ? [...data.due, ...data.coming_up, ...data.paused] : [];
  return (
    <div className="mt-1 w-full max-w-lg" data-testid="reminder-card">
      {all.length > 0 ? (
        <RowList>
          {all.map((r) => (
            <ReminderRow key={r.id} reminder={r} />
          ))}
        </RowList>
      ) : (
        <p className="m-0 text-sm text-muted-foreground" role="status">
          {data ? "You have no reminders." : list.isError ? "Lumogis couldn't load your reminders." : "Loading reminders…"}
        </p>
      )}
    </div>
  );
}

export function ReminderCard({ card }: { card: ChatReminderCard }): JSX.Element {
  return card.kind === "list" ? <ListCard /> : <DraftCard key={card.id} draft={card} />;
}
