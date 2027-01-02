// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One reminder with its actions (LUM-1143), as a list item: on the page and in the chat.

import { useState } from "react";

import { useConfirm } from "@/components/page/ConfirmDialog";
import { RowActions, type RowAction } from "@/components/page/RowActions";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";

import {
  changeReminder,
  deleteReminder,
  finishReminder,
  pauseReminder,
  resumeReminder,
  snoozeReminder,
  useReminderMutation,
  type Reminder,
  type ReminderDraft,
  type SnoozeFor,
} from "../../api/reminders";
import { ApiError } from "../../api/client";
import { ReminderForm } from "./ReminderForm";
import { IN_THE_PAST, reminderErrorText, snoozedUntil } from "./reminderWords";

const SNOOZE: ReadonlyArray<{ value: SnoozeFor; label: string }> = [
  { value: "ten_minutes", label: "10 minutes" },
  { value: "one_hour", label: "1 hour" },
  { value: "tomorrow", label: "Tomorrow at 9" },
];

export function ReminderRow({ reminder }: { reminder: Reminder }): JSX.Element {
  const { id, text, state, snoozed_until } = reminder;
  /** `null`: not changing; else the refusal that opened the form ("" for none). */
  const [form, setForm] = useState<string | null>(null);
  /** The form opened because Resume was refused: saving resumes too. */
  const [resuming, setResuming] = useState(false);
  const [error, setError] = useState("");
  const { confirm, dialog } = useConfirm();

  const act = useReminderMutation((client, action: "done" | "pause" | "resume" | "delete" | SnoozeFor): Promise<unknown> => {
    if (action === "done") return finishReminder(client, id);
    if (action === "pause") return pauseReminder(client, id);
    if (action === "resume") return resumeReminder(client, id);
    if (action === "delete") return deleteReminder(client, id);
    return snoozeReminder(client, id, action);
  });
  const save = useReminderMutation((client, draft: ReminderDraft) => changeReminder(client, id, draft));

  function run(action: Parameters<typeof act.mutate>[0]) {
    setError("");
    act.mutate(action, {
      onError: (e) => {
        // A one-time reminder whose time passed while paused needs a new time.
        if (e instanceof ApiError && e.code === "in_the_past") {
          setResuming(action === "resume");
          setForm(IN_THE_PAST);
        } else setError(reminderErrorText(e));
      },
    });
  }

  async function remove() {
    if (await confirm({ title: "Delete this reminder?", description: text, confirmLabel: "Delete reminder" })) {
      run("delete");
    }
  }

  function close() {
    setForm(null);
    setResuming(false);
  }

  const change: RowAction = { label: "Change", onSelect: () => setForm("") };
  const del: RowAction = { label: "Delete", onSelect: () => void remove(), destructive: true };
  const pause: RowAction = { label: "Pause", onSelect: () => run("pause") };
  const menu =
    state === "due"
      ? reminder.repeat === "none"
        ? [del]
        : [pause, del]
      : state === "paused"
        ? [change, del]
        : [change, pause, del];

  return (
    <li className="px-4 py-3" data-testid="reminder-row">
      {form !== null ? (
        <ReminderForm
          initial={reminder}
          initialError={form}
          submitLabel="Save"
          onSubmit={async (draft) => {
            await save.mutateAsync(draft);
            // A refusal here stays in the form, so that the time can be chosen again.
            if (resuming) await act.mutateAsync("resume");
            close();
          }}
          onCancel={close}
        />
      ) : (
        // On a phone the buttons take a second line; the menu stays beside the text.
        <div className="flex flex-wrap items-start gap-2 sm:flex-nowrap sm:items-center">
          <div className="min-w-0 flex-1">
            <p className="m-0 text-sm font-medium break-words">{text}</p>
            <p className="m-0 text-xs text-muted-foreground">{reminder.when}</p>
            {snoozed_until ? (
              <p className="m-0 text-xs text-muted-foreground">{snoozedUntil(snoozed_until, reminder.timezone)}</p>
            ) : null}
          </div>
          {state === "coming_up" && !snoozed_until ? null : (
            <div className="order-last flex w-full gap-2 sm:order-none sm:w-auto">
              {state === "paused" ? (
                <Button type="button" variant="outline" onClick={() => run("resume")}>
                  Resume
                </Button>
              ) : (
                <Button type="button" variant={state === "due" ? "default" : "outline"} onClick={() => run("done")}>
                  Done
                </Button>
              )}
              {state === "due" ? (
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button type="button" variant="outline" />}>Snooze</DropdownMenuTrigger>
                  <DropdownMenuContent align="start" className="w-auto min-w-40">
                    {SNOOZE.map((s) => (
                      <DropdownMenuItem key={s.value} onClick={() => run(s.value)}>
                        {s.label}
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              ) : null}
            </div>
          )}
          <RowActions label={`More actions for ${text}`} items={menu} />
        </div>
      )}
      {error ? (
        <p role="alert" className="m-0 mt-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}
      {dialog}
    </li>
  );
}
