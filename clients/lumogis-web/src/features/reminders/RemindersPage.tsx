// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// `/reminders` (LUM-1143): the member's reminders as Due, Coming up and Paused, and the
// short form for a new one.

import { BellRing } from "lucide-react";
import { useState } from "react";

import { EmptyState } from "@/components/page/EmptyState";
import { ErrorState } from "@/components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { PageHeader } from "@/components/page/PageHeader";
import { RowList } from "@/components/page/RowList";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { notifySaved } from "@/copy/feedback";
import { pageDocs } from "@/copy/helpDocs";

import { randomUuid } from "../../util/uuid";
import { createReminder, useReminderMutation, useReminders, type Reminder, type ReminderDraft } from "../../api/reminders";
import { CannotRingAlert } from "./CannotRingAlert";
import { ReminderForm } from "./ReminderForm";
import { ReminderRow } from "./ReminderRow";

function Section({ title, reminders }: { title: string; reminders: Reminder[] }): JSX.Element | null {
  if (reminders.length === 0) return null;
  return (
    <section className="mb-6" aria-label={title}>
      <h2 className="m-0 mb-2 text-base font-semibold">{title}</h2>
      <RowList>
        {reminders.map((r) => (
          <ReminderRow key={r.id} reminder={r} />
        ))}
      </RowList>
    </section>
  );
}

/** A new reminder's id is made when the form opens, so a second press saves nothing twice. */
function NewReminder({ id, onClose }: { id: string; onClose: () => void }): JSX.Element {
  const create = useReminderMutation((client, draft: ReminderDraft) => createReminder(client, id, draft));
  return (
    <Card className="mb-6">
      <CardContent>
        <ReminderForm
          submitLabel="Set reminder"
          onSubmit={async (draft) => {
            await create.mutateAsync(draft);
            notifySaved("reminder");
            onClose();
          }}
          onCancel={onClose}
        />
      </CardContent>
    </Card>
  );
}

export function RemindersPage(): JSX.Element {
  const list = useReminders();
  const [newId, setNewId] = useState<string | null>(null);
  const data = list.data;
  const empty = data !== undefined && data.due.length + data.coming_up.length + data.paused.length === 0;

  return (
    <section>
      <PageHeader
        title="Reminders"
        description="Your phone rings at the time you set, in quiet hours too."
        docs={pageDocs("reminders")}
        action={
          newId === null ? (
            <Button type="button" onClick={() => setNewId(randomUuid())}>
              New reminder
            </Button>
          ) : undefined
        }
      />
      {data && !data.can_ring ? (
        <CannotRingAlert className="mb-4" />
      ) : null}
      {newId !== null ? <NewReminder key={newId} id={newId} onClose={() => setNewId(null)} /> : null}
      {list.isPending ? (
        <LoadingPlaceholder label="Loading reminders">
          <SkeletonText />
        </LoadingPlaceholder>
      ) : list.isError && !data ? (
        <ErrorState message="Lumogis couldn't load your reminders." onRetry={() => void list.refetch()} />
      ) : data ? (
        <>
          <Section title="Due" reminders={data.due} />
          <Section title="Coming up" reminders={data.coming_up} />
          <Section title="Paused" reminders={data.paused} />
          {empty && newId === null ? (
            <EmptyState
              title="No reminders yet"
              helperText="Set one for something you don't want to forget."
              icon={<BellRing aria-hidden="true" />}
            />
          ) : null}
        </>
      ) : null}
    </section>
  );
}
