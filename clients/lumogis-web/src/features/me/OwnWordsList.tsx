// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1145 — what Lumogis read, one card per place, to check, change and save; and
// after saving, the older mail like it. Nothing is stored before Save, and no older
// mail moves without its ticked list.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

import { moveFailure, moveMail, type MoveResult } from "../../api/emailMoves";
import {
  olderMail,
  saveOwnWords,
  turnDownSuggestion,
  type SenderPick,
} from "../../api/emailOwnWords";
import { fetchRecipientSuggestions } from "../../api/emailRecipients";
import type { CategoryItem, RuleMatch } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import type { DescribedError } from "../../copy/errors";
import { MoveOffer } from "../email/MoveOffer";
import { count, mails } from "../email/moveWords";
import { OlderMailList } from "../email/OlderMailList";
import { RecipientInput } from "../email/RecipientInput";
import { reveal } from "../email/reveal";
import { ruleSentence } from "../email/ruleSentence";
import {
  descriptionOf,
  draftProblem,
  draftRules,
  MAX_DESCRIPTION,
  OWN_SAVE_KEY,
  pickKey,
  saveBody,
  saveFailure,
  targetOf,
  turnedOn,
  type Draft,
  type Part,
  type SenderChoice,
} from "./sentences";

export interface Saved {
  labels: number;
  rules: number;
  offers: Offer[];
}

/** Older mail to look for: what a saved rule matches, or what a suggestion was made from. */
export interface Offer {
  slug: string;
  match?: RuleMatch;
  key?: string;
  /** The label the mail is in now. */
  fromLabel?: boolean;
}

/** "Saved 2 labels and 3 rules." and the older mail like each rule. */
export function SavedResult({
  saved,
  items,
  onClose,
}: {
  saved: Saved;
  items: CategoryItem[];
  onClose: () => void;
}): JSX.Element {
  // One look at the mailbox after the other.
  const [looked, setLooked] = useState(0);
  const next = useCallback((i: number) => setLooked((n) => Math.max(n, i + 1)), []);
  const what = [
    saved.labels ? count(saved.labels, "label") : "",
    saved.rules ? count(saved.rules, "rule") : "",
  ]
    .filter(Boolean)
    .join(" and ");
  return (
    <div ref={reveal} tabIndex={-1} className="mt-3 flex flex-col gap-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <p className="m-0 font-medium" role="status">
          Saved {what}.
        </p>
        <Button type="button" variant="ghost" size="icon-sm" aria-label="Dismiss" onClick={onClose}>
          ×
        </Button>
      </div>
      {saved.offers.slice(0, looked + 1).map((offer, i) => (
        <OlderOffer
          key={JSON.stringify(offer)}
          offer={offer}
          items={items}
          onLooked={() => next(i)}
        />
      ))}
    </div>
  );
}

function OlderOffer({
  offer,
  items,
  onLooked,
}: {
  offer: Offer;
  items: CategoryItem[];
  onLooked: () => void;
}): JSX.Element | null {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [moved, setMoved] = useState<MoveResult | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const olderQ = useQuery({
    queryKey: ["email", "own-older", offer.slug, offer.match ?? offer.key],
    queryFn: () =>
      olderMail(
        client,
        offer.match
          ? { slug: offer.slug, match: offer.match }
          : { slug: offer.slug, key: offer.key as string },
      ),
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  const settled = !olderQ.isPending;
  useEffect(() => {
    if (settled) onLooked();
  }, [settled, onLooked]);

  const nameOf = (slug: string) => items.find((c) => c.slug === slug)?.label ?? slug;
  const toName = nameOf(offer.slug);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["email", "own-older"] });
    void queryClient.invalidateQueries({ queryKey: ["email-labels"] });
    void queryClient.invalidateQueries({ queryKey: ["email", "signals"] });
    void queryClient.invalidateQueries({ queryKey: ["email", "moves", "recent"] });
  };
  const moveM = useMutation({
    mutationFn: (ids: string[]) => moveMail(client, ids, offer.slug),
    onSuccess: (res) => {
      setMoved(res);
      refresh();
    },
  });

  if (moved) {
    return dismissed ? null : (
      <MoveOffer
        steps={moved.steps}
        moved={moved.moved}
        skipped={moved.skipped.length}
        toName={toName}
        to={offer.slug}
        nameOf={nameOf}
        offer={false}
        onChanged={refresh}
        onClose={() => setDismissed(true)}
      />
    );
  }
  if (olderQ.isError) {
    return <p className="m-0">Couldn't look for older mail for {toName}.</p>;
  }
  const data = olderQ.data;
  if (!data || data.mails.length === 0) return null;
  const what = offer.match ? ruleSentence(offer.match, toName) : toName;
  return (
    <div className="flex flex-col gap-2 rounded-lg border bg-muted/50 px-3 py-2">
      {open ? (
        <OlderMailList
          heading={`Older mail to move to ${toName}`}
          mails={data.mails}
          left={left}
          onLeftChange={setLeft}
          showFrom
          more={data.more}
          checked={data.checked}
          folder={data.folder}
          busy={moveM.isPending}
          onMove={(ids) => moveM.mutate(ids)}
          onNotNow={() => setOpen(false)}
        />
      ) : (
        <p className="m-0 break-words">
          Older mail like this is still in your inbox{" "}
          <span className="text-muted-foreground">({what})</span>.{" "}
          <Button type="button" variant="link" size="sm" onClick={() => setOpen(true)}>
            {offer.fromLabel ? "Move them too" : "Show them"}
          </Button>
        </p>
      )}
      {moveM.isError ? (
        <p className="m-0 text-destructive" role="alert">
          {moveFailure(moveM.error, "Couldn't move them. Try again.")}
        </p>
      ) : null}
    </div>
  );
}

function senderLine(pick: SenderPick): string {
  return [
    pick.name,
    pick.kind === "domain" ? `Everyone at ${pick.value}` : pick.value,
    mails(pick.mails),
  ]
    .filter(Boolean)
    .join(" · ");
}

const focusInput = (el: HTMLDivElement | null) => el?.querySelector("input")?.focus();

function Tick({
  checked,
  onChange,
  children,
}: {
  checked: boolean;
  onChange: (on: boolean) => void;
  children: ReactNode;
}): JSX.Element {
  return (
    <Label className="min-h-8 items-start">
      <Checkbox checked={checked} onCheckedChange={(on: boolean) => onChange(on)} />
      <span className="min-w-0 leading-snug break-words [overflow-wrap:anywhere]">{children}</span>
    </Label>
  );
}

function SenderTicks({
  choice,
  onChange,
}: {
  choice: SenderChoice;
  onChange: (next: SenderChoice) => void;
}): JSX.Element {
  const { client } = useAuth();
  const suggest = useCallback(
    (q: string, signal?: AbortSignal) => fetchRecipientSuggestions(client, q, signal),
    [client],
  );
  const question =
    choice.picks.length === 0
      ? "Nobody by that name has written to you yet. Choose an address, or the AI at home goes by the description."
      : choice.chosen.length === 0 && !choice.typed.trim()
        ? "Which of these do you mean? Without a choice, the AI at home goes by the description."
        : null;
  return (
    <fieldset className="m-0 flex min-w-0 flex-col gap-1 border-0 p-0">
      <legend className="p-0 font-medium">From {choice.said}</legend>
      {question ? <p className="m-0 text-muted-foreground">{question}</p> : null}
      {choice.picks.map((p) => {
        const key = pickKey(p);
        return (
          <Tick
            key={key}
            checked={choice.chosen.includes(key)}
            onChange={(on) =>
              onChange({
                ...choice,
                chosen: on ? [...choice.chosen, key] : choice.chosen.filter((c) => c !== key),
              })
            }
          >
            {senderLine(p)}
          </Tick>
        );
      })}
      {choice.typing ? (
        <div ref={focusInput}>
          <RecipientInput
            suggest={suggest}
            label={`Address for ${choice.said}`}
            placeholder="name@example.com"
            value={choice.typed}
            onChange={(typed) =>
              onChange({
                ...choice,
                typed,
                // One address instead of the whole company.
                chosen: choice.chosen.filter((key) => {
                  const domain = key.startsWith("domain:") ? key.slice(7) : null;
                  return !domain || !typed.toLowerCase().includes(`@${domain}`);
                }),
              })
            }
          />
        </div>
      ) : (
        <Button
          type="button"
          variant="link"
          size="sm"
          className="self-start px-0"
          onClick={() => onChange({ ...choice, typing: true })}
        >
          Type an address
        </Button>
      )}
    </fieldset>
  );
}

function DraftCard({
  draft,
  items,
  onChange,
  onRemove,
}: {
  draft: Draft;
  items: CategoryItem[];
  onChange: (next: Draft) => void;
  onRemove: () => void;
}): JSX.Element {
  const id = useId();
  const target = targetOf(draft, items);
  const name = target?.label ?? draft.name;
  const description = descriptionOf(draft, items);
  const rules = draftRules(draft);
  const on = turnedOn(draft, items);
  const categories = items.filter((c) => !c.parent && (c.enabled || c.slug === draft.parent));
  const parentLabel = items.find((c) => c.slug === target?.parent)?.label;
  const setPart = (i: number, part: Part) =>
    onChange({ ...draft, parts: draft.parts.map((p, n) => (n === i ? part : p)) });
  const nothing =
    !!target && rules.length === 0 && description === null && on.length === 0 &&
    draft.parts.every((p) => p.senders.length === 0 && p.values.length === 0);

  return (
    <li
      data-draft={draft.id}
      aria-label={name || "New label"}
      className="flex min-w-0 flex-col gap-2 rounded-lg border p-3"
    >
      <div className="flex flex-wrap items-start gap-2">
        <h3 className="m-0 min-w-0 flex-1 break-words text-sm font-semibold">
          {draft.slug ? name : "New label"}
          {draft.slug && parentLabel ? (
            <span className="font-normal text-muted-foreground"> in {parentLabel}</span>
          ) : null}
        </h3>
        <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${name}`} onClick={onRemove}>
          Remove
        </Button>
      </div>
      {draft.slug ? null : (
        <div className="grid gap-2 sm:grid-cols-2">
          <div className="flex min-w-0 flex-col gap-1.5">
            <Label htmlFor={`${id}-name`}>Name</Label>
            <Input
              id={`${id}-name`}
              maxLength={64}
              value={draft.name}
              onChange={(e) => onChange({ ...draft, name: e.target.value })}
            />
          </div>
          {target ? (
            <p className="m-0 self-end">You already have {target.label}. This goes there.</p>
          ) : (
            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor={`${id}-category`}>Category</Label>
              <Select
                items={categories.map((c) => ({ value: c.slug, label: c.label }))}
                value={draft.parent}
                onValueChange={(v) => onChange({ ...draft, parent: String(v ?? "") })}
              >
                <SelectTrigger
                  id={`${id}-category`}
                  aria-label={`Category of ${name}`}
                  className="w-full"
                >
                  <SelectValue placeholder="Choose a category" />
                </SelectTrigger>
                <SelectContent>
                  {categories.map((c) => (
                    <SelectItem key={c.slug} value={c.slug}>
                      {c.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
        </div>
      )}
      {on.length > 0 ? (
        <p className="m-0">
          {on.map((c) => c.label).join(" and ")} {on.length === 1 ? "is" : "are"} switched off.
          Saving turns {on.length === 1 ? "it" : "them"} on.
        </p>
      ) : null}
      {draft.exception ? (
        <p className="m-0">Lumogis can't do exceptions yet. Check this one.</p>
      ) : null}
      {draft.parts.map((part, i) => (
        <div key={i} className="flex min-w-0 flex-col gap-2 empty:hidden">
          {part.senders.map((choice, n) => (
            <SenderTicks
              key={n}
              choice={choice}
              onChange={(next) =>
                setPart(i, { ...part, senders: part.senders.map((s, x) => (x === n ? next : s)) })
              }
            />
          ))}
          {part.values.map((v, n) => (
            <Tick
              key={pickKey(v.pick)}
              checked={v.on}
              onChange={(ticked) =>
                setPart(i, {
                  ...part,
                  values: part.values.map((x, m) => (m === n ? { ...x, on: ticked } : x)),
                })
              }
            >
              {senderLine(v.pick)}
            </Tick>
          ))}
        </div>
      ))}
      {rules.length > 0 ? (
        <ul role="list" aria-label={`Rules for ${name}`} className="m-0 list-none p-0">
          {rules.map((match) => (
            <li key={JSON.stringify(match)} className="break-words [overflow-wrap:anywhere]">
              {ruleSentence(match, name)}
            </li>
          ))}
        </ul>
      ) : null}
      {description !== null ? (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-description`}>The AI at home goes by this:</Label>
          <Textarea
            id={`${id}-description`}
            maxLength={MAX_DESCRIPTION}
            value={description}
            onChange={(e) =>
              onChange({ ...draft, edited: e.target.value, editedFor: target?.slug })
            }
          />
        </div>
      ) : null}
      {nothing ? <p className="m-0 text-muted-foreground">You have this already.</p> : null}
    </li>
  );
}

export function OwnWordsList({
  drafts,
  setDrafts,
  items,
  busy = false,
  fromLabel = false,
  onCancel,
  onSaved,
  children,
}: {
  drafts: Draft[];
  setDrafts: (next: Draft[]) => void;
  items: CategoryItem[];
  /** Still reading: the list isn't complete. */
  busy?: boolean;
  /** An accepted suggestion whose mail is in another label now. */
  fromLabel?: boolean;
  onCancel: () => void;
  onSaved?: () => void;
  /** The sentences that gave no card. */
  children?: ReactNode;
}): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [saved, setSaved] = useState<Saved | null>(null);
  const [error, setError] = useState<DescribedError | null>(null);
  const body = saveBody(drafts, items);
  const problem = draftProblem(drafts, items);
  const empty = body.categories.length === 0 && body.rules.length === 0;

  const saveM = useMutation({
    mutationKey: OWN_SAVE_KEY,
    mutationFn: async (input: { body: ReturnType<typeof saveBody>; drafts: Draft[] }) => {
      const { categories, rules } = input.body;
      const res = await saveOwnWords(client, { categories, rules });
      // Taken, maybe under another name: don't suggest it again. It is saved either way.
      for (const { key } of input.drafts) {
        if (key) await turnDownSuggestion(client, key).catch(() => {});
      }
      return res;
    },
    onSuccess: async (res, input) => {
      setError(null);
      const offers: Offer[] = res.rules.map((r) => ({
        slug: r.category,
        match: r.match,
        fromLabel,
      }));
      // A suggested topic has no rule; its older mail is what it was made from.
      for (const draft of input.drafts) {
        if (!draft.key || draftRules(draft).length > 0) continue;
        const slug = input.body.categories.find((c) => c.label === draft.name.trim())?.slug;
        const existing = slug ?? targetOf(draft, items)?.slug;
        if (existing) offers.push({ slug: existing, key: draft.key, fromLabel });
      }
      // The names of new labels are needed by what is shown next.
      await queryClient.invalidateQueries({ queryKey: ["email-labels"] });
      setSaved({ labels: input.body.places, rules: res.rules.length, offers });
      setDrafts([]);
      onSaved?.();
    },
    onError: (e) => setError(saveFailure(e)),
  });

  return (
    <div className="flex flex-col gap-3 text-sm">
      {drafts.length > 0 ? (
        // A change made while saving would be lost.
        <fieldset disabled={saveM.isPending} className="m-0 min-w-0 border-0 p-0">
          <ul role="list" aria-label="To check" className="m-0 flex list-none flex-col gap-2 p-0">
            {drafts.map((d) => (
              <DraftCard
                key={d.id}
                draft={d}
                items={items}
                onChange={(next) => setDrafts(drafts.map((x) => (x.id === d.id ? next : x)))}
                onRemove={() => setDrafts(drafts.filter((x) => x.id !== d.id))}
              />
            ))}
          </ul>
        </fieldset>
      ) : null}
      {children}
      {drafts.length > 0 ? (
        <>
          <p className="m-0 text-muted-foreground">
            Nothing is saved until you press Save. The list is lost if you leave this page.
          </p>
          {problem ? (
            <p className="m-0 text-destructive" role="status">
              {problem}
            </p>
          ) : null}
          <ErrorAlert error={error} />
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              disabled={busy || empty || !!problem || saveM.isPending}
              onClick={() => saveM.mutate({ body, drafts })}
            >
              Save
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={saveM.isPending}
              onClick={() => {
                setError(null);
                onCancel();
              }}
            >
              Cancel
            </Button>
          </div>
        </>
      ) : null}
      {saved ? (
        <SavedResult
          key={saveM.submittedAt}
          saved={saved}
          items={items}
          onClose={() => setSaved(null)}
        />
      ) : null}
    </div>
  );
}
