// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The short form for a reminder (LUM-1143): new on the page, Change on a row, and Change in
// the chat card. Date and time are wall-clock values; the server works out the instant.

import { useId, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

import type { ReminderDraft } from "../../api/reminders";
import { WEEKDAYS, reminderErrorText, tomorrow } from "./reminderWords";

type Choice = "none" | "day" | "weekdays" | "week" | "month" | "year";

const CHOICES: ReadonlyArray<{ value: Choice; label: string }> = [
  { value: "none", label: "Once" },
  { value: "day", label: "Daily" },
  { value: "weekdays", label: "Weekdays" },
  { value: "week", label: "Weekly" },
  { value: "month", label: "Monthly" },
  { value: "year", label: "Yearly" },
];

const WORKING_WEEK: ReminderDraft["weekdays"] = ["mon", "tue", "wed", "thu", "fri"];

/** "Weekdays" is a week rule with Monday to Friday; it has no value of its own on the server. */
function choiceFor(draft: Partial<ReminderDraft>): Choice {
  const days = draft.weekdays ?? [];
  const isWorkingWeek = days.length === 5 && WORKING_WEEK.every((d) => days.includes(d));
  if (draft.repeat === "week" && (draft.every ?? 1) === 1 && isWorkingWeek) return "weekdays";
  return draft.repeat ?? "none";
}

export interface ReminderFormProps {
  /** Filled in when changing a reminder or a suggestion; else tomorrow at 9:00, once. */
  initial?: Partial<ReminderDraft>;
  submitLabel: string;
  /** Rejects with the API's error, which the form shows. */
  onSubmit: (draft: ReminderDraft) => Promise<unknown>;
  onCancel?: () => void;
  /** Why the form opened, when it opened on a refusal. */
  initialError?: string;
}

export function ReminderForm({ initial = {}, submitLabel, onSubmit, onCancel, initialError }: ReminderFormProps): JSX.Element {
  const id = useId();
  const [text, setText] = useState(initial.text ?? "");
  const [date, setDate] = useState(initial.date ?? tomorrow());
  const [time, setTime] = useState(initial.time ?? "09:00");
  const [choice, setChoice] = useState<Choice>(() => choiceFor(initial));
  const [days, setDays] = useState<ReminderDraft["weekdays"]>(initial.weekdays ?? []);
  const [every, setEvery] = useState(String(initial.every ?? 1));
  const [error, setError] = useState(initialError ?? "");
  const [saving, setSaving] = useState(false);
  // The word behind "Every [3]"; Once and Weekdays take no number.
  const unit = choice === "none" || choice === "weekdays" ? null : choice;

  function choose(next: Choice) {
    if (next === choice) return;
    setChoice(next);
    setEvery("1"); // "3" meant months, not weeks
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setSaving(true);
    try {
      await onSubmit({
        text: text.trim(),
        date,
        time,
        repeat: choice === "weekdays" ? "week" : choice,
        every: unit ? Number(every) || 1 : 1,
        weekdays: choice === "weekdays" ? WORKING_WEEK : choice === "week" ? days : [],
      });
    } catch (e) {
      setError(reminderErrorText(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3" aria-label="Reminder">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-text`}>What</Label>
        <Input
          id={`${id}-text`}
          value={text}
          maxLength={500}
          required
          autoComplete="off"
          onChange={(e) => setText(e.target.value)}
        />
      </div>
      <div className="flex flex-wrap gap-3">
        <div className="flex min-w-36 flex-1 flex-col gap-1.5">
          <Label htmlFor={`${id}-date`}>Date</Label>
          <Input id={`${id}-date`} type="date" value={date} required onChange={(e) => setDate(e.target.value)} />
        </div>
        <div className="flex min-w-28 flex-1 flex-col gap-1.5">
          <Label htmlFor={`${id}-time`}>Time</Label>
          <Input id={`${id}-time`} type="time" value={time} required onChange={(e) => setTime(e.target.value)} />
        </div>
        <div className="flex min-w-40 flex-1 flex-col gap-1.5">
          <Label htmlFor={`${id}-repeat`}>Repeat</Label>
          <Select value={choice} onValueChange={(v) => v && choose(v as Choice)}>
            <SelectTrigger id={`${id}-repeat`} className="w-full data-[size=default]:h-9">
              <SelectValue>{(v: Choice) => CHOICES.find((c) => c.value === v)?.label}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              {CHOICES.map((c) => (
                <SelectItem key={c.value} value={c.value}>
                  {c.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      {choice === "week" ? (
        <fieldset className="m-0 border-0 p-0">
          <legend className="mb-1.5 p-0 text-sm font-medium">Days</legend>
          <div className="grid max-w-md grid-cols-7 gap-1">
            {WEEKDAYS.map((day) => {
              const on = days.includes(day.key);
              return (
                <Button
                  key={day.key}
                  type="button"
                  variant={on ? "default" : "outline"}
                  className="min-w-0 px-0"
                  aria-pressed={on}
                  aria-label={day.long}
                  onClick={() => setDays(on ? days.filter((d) => d !== day.key) : [...days, day.key])}
                >
                  {day.short}
                </Button>
              );
            })}
          </div>
          <p className="m-0 mt-1 text-xs text-muted-foreground">With no day chosen, it uses the day of the date.</p>
        </fieldset>
      ) : null}
      {unit ? (
        <div className="flex items-center gap-2 text-sm">
          <Label htmlFor={`${id}-every`}>Every</Label>
          <Input
            id={`${id}-every`}
            type="number"
            inputMode="numeric"
            min={1}
            max={52}
            required
            aria-describedby={`${id}-unit`}
            className="w-20"
            value={every}
            onChange={(e) => setEvery(e.target.value)}
          />
          <span id={`${id}-unit`}>{Number(every) === 1 ? unit : `${unit}s`}</span>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="m-0 text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={saving || !text.trim()}>
          {submitLabel}
        </Button>
        {onCancel ? (
          <Button type="button" variant="ghost" disabled={saving} onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
      </div>
    </form>
  );
}
