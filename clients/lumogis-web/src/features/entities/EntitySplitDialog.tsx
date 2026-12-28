// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "These are two different…" dialog (LUM-968) — split an entry that is really two.
//
// Step 1 lists what mentions the entry (documents, chats, notes, AI-tool additions),
// grouped by the other entries they mention; the member ticks what belongs to the
// other one. Nothing is ticked at first. Step 2 names the new entry and says, before
// anything is sent, what stays and what moves. The new entry always keeps every name
// of this one (the server adds them; this dialog only shows them), so the request's
// `other_names` holds only names added here. Grouping, ownership and what moves are
// decided and proven on the server (pytest, live Postgres); this file proves the
// request shape, the copy, and how the server's refusals are shown.

import { useEffect, useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import type { ApiClient } from "../../api/client";
import {
  getSplitSuggestions,
  parseEntityEditError,
  splitEntity,
  type EntityCard,
  type EntityEditError,
  type EntityMovableMention,
  type EntitySplitResponse,
  type EntitySplitSuggestions,
} from "../../api/search";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { Switch } from "../../components/ui/switch";

export interface EntitySplitDialogProps {
  /** The entry being split (this page's); needs `version`. */
  entry: EntityCard;
  client: ApiClient;
  onClose: () => void;
  /** Called with the server's answer after a successful split. */
  onSplit: (res: EntitySplitResponse) => void;
  /** "Reload" after a version conflict, or when a mention is gone (a split may have landed). */
  onReload?: () => void;
}

const KIND_LABEL: Record<string, string> = {
  document: "Document",
  chat: "Chat",
  note: "Note",
  ai_tool: "AI tool",
};

const formatDate = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString();
};

const groupHeading = (names: string[]): string =>
  names.length > 0 ? `With ${names.join(", ")}` : "Mentioned together";

export function EntitySplitDialog({
  entry,
  client,
  onClose,
  onSplit,
  onReload,
}: EntitySplitDialogProps): JSX.Element {
  const baseId = useId();
  const [step, setStep] = useState<1 | 2>(1);
  const [suggestions, setSuggestions] = useState<EntitySplitSuggestions | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [ticked, setTicked] = useState<ReadonlySet<number>>(new Set());
  const [name, setName] = useState("");
  const [extra, setExtra] = useState<string[]>([]);
  const [extraDraft, setExtraDraft] = useState("");
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<EntityEditError | "generic" | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    getSplitSuggestions(client, entry.entity_id, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setSuggestions(res);
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setLoadFailed(true);
      });
    return () => ctrl.abort();
  }, [client, entry.entity_id]);

  const listed = useMemo(
    () =>
      suggestions === null
        ? 0
        : suggestions.groups.reduce((n, g) => n + g.items.length, 0) +
          suggestions.ungrouped.length,
    [suggestions],
  );
  const everyListedTicked = listed > 0 && ticked.size === listed;
  const takesAll = everyListedTicked && suggestions !== null && !suggestions.truncated;
  const canContinue = ticked.size > 0 && !takesAll;

  const trimmed = name.trim();
  const sameName = trimmed.toLowerCase() === entry.name.trim().toLowerCase();
  const canSplit = canContinue && trimmed.length > 0 && !sameName && !busy;

  const toggleItems = (items: EntityMovableMention[], on: boolean): void => {
    setTicked((prev) => {
      const next = new Set(prev);
      for (const it of items) {
        if (on) next.add(it.relation_id);
        else next.delete(it.relation_id);
      }
      return next;
    });
  };

  const addExtra = (): void => {
    const v = extraDraft.trim();
    if (v.length === 0) return;
    const known = [entry.name, ...entry.aliases, trimmed, ...extra].map((s) => s.toLowerCase());
    if (!known.includes(v.toLowerCase())) setExtra((prev) => [...prev, v]);
    setExtraDraft("");
  };

  const onSubmit = async (): Promise<void> => {
    if (!canSplit) return;
    setBusy(true);
    setError(null);
    try {
      const res = await splitEntity(client, entry.entity_id, {
        version: entry.version ?? 1,
        name: trimmed,
        relation_ids: [...ticked],
        other_names: extra,
        remove_from_original: [...removed],
      });
      onSplit(res);
    } catch (err) {
      setError(parseEntityEditError(err) ?? "generic");
    } finally {
      setBusy(false);
    }
  };

  const renderItem = (it: EntityMovableMention): JSX.Element => {
    const id = `${baseId}-item-${it.relation_id}`;
    return (
      <li key={it.relation_id} className="flex items-start gap-2">
        <Checkbox
          id={id}
          aria-label={it.title}
          checked={ticked.has(it.relation_id)}
          onCheckedChange={(on) => toggleItems([it], on === true)}
        />
        <Label htmlFor={id} className="min-w-0 flex-col items-start gap-0 font-normal">
          <span className="break-words">{it.title}</span>
          <span className="text-xs text-muted-foreground">
            {KIND_LABEL[it.kind] ?? it.kind} · {formatDate(it.mentioned_at)}
          </span>
        </Label>
      </li>
    );
  };

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent data-testid="entity-split-dialog">
        <div className="flex flex-col gap-3">
          <DialogHeader>
            <DialogTitle>
              {step === 1 ? "Which belong to the other one?" : "Name the new entry"}
            </DialogTitle>
          </DialogHeader>

          {step === 1 && (
            <>
              <p className="m-0 text-xs text-muted-foreground">
                Tick what is about a different “{entry.name}”. Everything else stays here.
              </p>
              {suggestions === null && !loadFailed && (
                <p className="m-0 text-xs text-muted-foreground">Looking…</p>
              )}
              {loadFailed && (
                <Alert variant="destructive">
                  <AlertDescription>Couldn&apos;t load the mentions. Try again.</AlertDescription>
                </Alert>
              )}
              {suggestions !== null && (
                <div className="flex max-h-[50vh] flex-col gap-3 overflow-y-auto">
                  {suggestions.groups.map((g, gi) => {
                    const all = g.items.every((it) => ticked.has(it.relation_id));
                    return (
                      <section
                        key={gi}
                        className="flex flex-col gap-2 rounded-md border p-2"
                        data-testid="split-group"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="min-w-0">
                            <p className="m-0 text-sm font-medium break-words">
                              {groupHeading(g.co_mentioned)}
                            </p>
                            <p className="m-0 text-xs text-muted-foreground">
                              {formatDate(g.first_at)} – {formatDate(g.last_at)}
                            </p>
                          </div>
                          <span className="flex shrink-0 items-center gap-2 text-xs">
                            <Switch
                              size="sm"
                              checked={all}
                              aria-label={`Belongs to the new entry: ${groupHeading(g.co_mentioned)}`}
                              onCheckedChange={(on) => toggleItems(g.items, on === true)}
                            />
                            <span aria-hidden="true">Belongs to the new entry</span>
                          </span>
                        </div>
                        <ul role="list" className="m-0 flex list-none flex-col gap-1.5 p-0">
                          {g.items.map(renderItem)}
                        </ul>
                      </section>
                    );
                  })}
                  {suggestions.ungrouped.length > 0 && (
                    <section className="flex flex-col gap-2 rounded-md border p-2">
                      <p className="m-0 text-sm font-medium">Not grouped</p>
                      <ul role="list" className="m-0 flex list-none flex-col gap-1.5 p-0">
                        {suggestions.ungrouped.map(renderItem)}
                      </ul>
                    </section>
                  )}
                  {listed === 0 && (
                    <p className="m-0 text-xs text-muted-foreground">
                      Nothing mentions this entry yet.
                    </p>
                  )}
                </div>
              )}
              {suggestions?.truncated && (
                <p className="m-0 text-xs text-muted-foreground" data-testid="split-truncated">
                  Showing the newest {listed} of {suggestions.total}. The others stay with this
                  entry.
                </p>
              )}
              {takesAll && (
                <p className="m-0 text-xs text-muted-foreground" data-testid="split-takes-all">
                  To give all of these a new name, use Edit names instead.
                </p>
              )}
            </>
          )}

          {step === 2 && (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`${baseId}-name`}>Name of the new entry</Label>
                <Input
                  id={`${baseId}-name`}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  autoFocus
                  aria-invalid={sameName && trimmed.length > 0}
                />
                {sameName && trimmed.length > 0 && (
                  <p className="m-0 text-xs text-destructive" data-testid="split-same-name">
                    That is this entry&apos;s name. Pick a different one.
                  </p>
                )}
              </div>
              <p className="m-0 text-xs text-muted-foreground" data-testid="split-inherited">
                The new entry also keeps this entry&apos;s names: {[entry.name, ...entry.aliases].join(", ")},
                so each document stays with the entry you chose when Lumogis reads it again.
              </p>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`${baseId}-extra`}>Add another name</Label>
                <div className="flex gap-2">
                  <Input
                    id={`${baseId}-extra`}
                    value={extraDraft}
                    onChange={(e) => setExtraDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addExtra();
                      }
                    }}
                  />
                  <Button type="button" variant="outline" onClick={addExtra}>
                    Add
                  </Button>
                </div>
                {extra.length > 0 && (
                  <ul role="list" className="m-0 flex list-none flex-wrap gap-1.5 p-0">
                    {extra.map((n) => (
                      <li key={n} className="flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs">
                        {n}
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-xs"
                          aria-label={`Remove ${n}`}
                          onClick={() => setExtra((prev) => prev.filter((x) => x !== n))}
                        >
                          ×
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {entry.aliases.length > 0 && (
                <div className="flex flex-col gap-1.5">
                  {entry.aliases.map((a) => {
                    const id = `${baseId}-rm-${a}`;
                    return (
                      <div key={a} className="flex items-center gap-2">
                        <Checkbox
                          id={id}
                          checked={removed.has(a)}
                          onCheckedChange={(on) =>
                            setRemoved((prev) => {
                              const next = new Set(prev);
                              if (on === true) next.add(a);
                              else next.delete(a);
                              return next;
                            })
                          }
                        />
                        <Label htmlFor={id} className="font-normal">
                          Remove “{a}” from “{entry.name}”
                        </Label>
                      </div>
                    );
                  })}
                  {removed.size > 0 && (
                    <p className="m-0 text-xs text-muted-foreground" data-testid="split-removal-note">
                      Documents that call “{entry.name}” by a removed name will move to the new entry
                      the next time Lumogis reads them.
                    </p>
                  )}
                </div>
              )}
              <p className="m-0 text-xs text-muted-foreground" data-testid="split-summary">
                {ticked.size} {ticked.size === 1 ? "mention moves" : "mentions move"} to the new
                entry. Lumogis won&apos;t suggest merging the two again. New mentions of “{entry.name}”
                will still go to “{entry.name}”; rename it first if that is not what you want.
              </p>
              <p className="m-0 text-xs text-muted-foreground">
                The new entry stays private unless a document you move is shared with your
                household. Then the household also sees the new entry and its names.
              </p>
            </>
          )}

          {error !== null && (
            <SplitErrorMessage error={error} onReload={onReload} onClose={onClose} name={trimmed} />
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            {step === 2 && (
              <Button type="button" variant="outline" onClick={() => setStep(1)} disabled={busy}>
                Back
              </Button>
            )}
            {step === 1 ? (
              <Button type="button" onClick={() => setStep(2)} disabled={!canContinue}>
                Next
              </Button>
            ) : (
              <Button type="button" onClick={() => void onSubmit()} disabled={!canSplit}>
                {busy ? "Splitting…" : "Split"}
              </Button>
            )}
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function SplitErrorMessage({
  error,
  onReload,
  onClose,
  name,
}: {
  error: EntityEditError | "generic";
  onReload?: () => void;
  onClose: () => void;
  name: string;
}): JSX.Element {
  const reload = onReload && (
    <Button type="button" variant="outline" size="sm" onClick={onReload}>
      Reload
    </Button>
  );
  if (error === "generic") {
    return <SplitAlert>Couldn&apos;t split this entry. Try again.</SplitAlert>;
  }
  switch (error.code) {
    case "name_in_use":
      return (
        <SplitAlert>
          You already have an entry called “{error.conflictingName ?? error.name ?? name}”.{" "}
          {error.conflictingEntityId !== null && (
            <Link
              to={`/entities/${encodeURIComponent(error.conflictingEntityId)}`}
              className="underline underline-offset-2"
              onClick={onClose}
            >
              Open it
            </Link>
          )}
        </SplitAlert>
      );
    case "version_conflict":
    case "relation_not_found":
      return (
        <SplitAlert>
          This entry changed since you opened this. Reload. {reload}
        </SplitAlert>
      );
    case "staged_entry":
      return (
        <SplitAlert>Lumogis is still checking this entry. Try again later.</SplitAlert>
      );
    case "split_takes_all":
      return (
        <SplitAlert>To give all of these a new name, use Edit names instead.</SplitAlert>
      );
    default:
      return <SplitAlert>Couldn&apos;t split this entry. Try again.</SplitAlert>;
  }
}

function SplitAlert({ children }: { children: React.ReactNode }): JSX.Element {
  return (
    <Alert variant="destructive">
      <AlertDescription>{children}</AlertDescription>
    </Alert>
  );
}
