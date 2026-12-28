// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Email categories, the labels inside them and classification rules (LUM-629,
// LUM-993, LUM-1146): one block per category with its labels, actions in a "…"
// menu, names only (the internal name is made from it, labelSlug.ts), and rules
// written as sentences. Turning one off or removing it moves its mail on the
// server (services/email_taxonomy.py): a label's to its category, a category's
// to People. So both ask first.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { notifyDone, notifySaved } from "@/copy/feedback";

import {
  getRules,
  getTaxonomy,
  putRules,
  putTaxonomy,
  reclassify,
  switchRule,
  type CategoryItem,
  type RuleItem,
} from "../../api/meEmailLabels";
import { ApiError } from "../../api/client";
import { countMail, saveOwnWords } from "../../api/emailOwnWords";
import { PEOPLE_CATEGORY } from "../../api/emailSources";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { RowActions, type RowAction } from "../../components/page/RowActions";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "../../components/ui/select";
import { describeError, type DescribedError } from "../../copy/errors";
import { ruleSentence } from "../email/ruleSentence";
import { LabelSuggestions } from "./LabelSuggestions";
import { labelSlug } from "./labelSlug";
import { OwnWordsBox } from "./OwnWordsBox";
import { SavedResult, type Saved } from "./OwnWordsList";
import { MAX_DESCRIPTION, parseSenders, saveFailure } from "./sentences";

type Confirm =
  | { kind: "off"; category: CategoryItem }
  | { kind: "delete"; category: CategoryItem }
  | { kind: "delete-rule"; rule: RuleItem; sentence: string }
  | null;

/** The one inline form that is open. */
type Editing = { kind: "name" | "hint" | "move" | "add"; slug: string; value: string } | null;

/** Mail Lumogis isn't sure about. It lives in People and is not listed as a label. */
const UNSURE = "other";

export function MeEmailLabelsView(): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [error, setError] = useState<DescribedError | null>(null);
  const [newCategory, setNewCategory] = useState("");
  const [ruleSender, setRuleSender] = useState("");
  const [saved, setSaved] = useState<Saved | null>(null);
  const [ruleKeywords, setRuleKeywords] = useState("");
  const [ruleBodyKeywords, setRuleBodyKeywords] = useState("");
  const [ruleCategory, setRuleCategory] = useState("");
  const [editing, setEditing] = useState<Editing>(null);
  const [confirm, setConfirm] = useState<Confirm>(null);

  const taxQ = useQuery({
    queryKey: ["email-labels", "taxonomy"],
    queryFn: () => getTaxonomy(client),
  });
  const rulesQ = useQuery({
    queryKey: ["email-labels", "rules"],
    queryFn: () => getRules(client),
  });

  const onErr = (e: unknown) => {
    const described = describeError(e, { action: "save your email labels" });
    setError(
      e instanceof ApiError && e.code === "category_has_labels"
        ? { ...described, message: "Move or remove its labels first." }
        : described,
    );
  };

  const taxM = useMutation({
    mutationFn: (patch: Parameters<typeof putTaxonomy>[1]) => putTaxonomy(client, patch),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["email-labels"] });
      setError(null);
      notifySaved();
    },
    onError: onErr,
  });

  // The PUT replaces every rule, so read the list now: the cached one can lack newer rules.
  const rulesM = useMutation({
    mutationFn: async (ruleId: string) => {
      const current = await getRules(client);
      return putRules(client, current.rules.filter((r) => r.rule_id !== ruleId).map(stripResponseFields));
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["email-labels", "rules"] });
      setError(null);
      notifyDone("Rules saved.");
    },
    onError: onErr,
  });

  const switchM = useMutation({
    mutationFn: (rule: RuleItem) => switchRule(client, rule.rule_id, !rule.enabled),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["email-labels", "rules"] });
      setError(null);
      notifySaved();
    },
    onError: onErr,
  });

  // The rule form. By sender: one per kind, since a rule holds only one.
  const senders = parseSenders(ruleSender);
  const list = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);
  const wordMatch = () => ({
    ...(list(ruleKeywords).length ? { subject_contains: list(ruleKeywords) } : {}),
    ...(list(ruleBodyKeywords).length ? { body_contains: list(ruleBodyKeywords) } : {}),
  });
  const senderMatches = () => [
    ...(senders.sender.length ? [{ sender: senders.sender, ...wordMatch() }] : []),
    ...(senders.domain.length ? [{ sender_domain: senders.domain, ...wordMatch() }] : []),
  ];

  // Without a sender, the words are the rule.
  const formMatches = () => {
    if (ruleSender.trim()) return senderMatches();
    const words = wordMatch();
    return Object.keys(words).length ? [words] : [];
  };

  const addRuleM = useMutation({
    mutationFn: (rules: Parameters<typeof saveOwnWords>[1]["rules"]) =>
      saveOwnWords(client, { categories: [], rules }),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ["email-labels"] });
      setError(null);
      setRuleSender("");
      setRuleKeywords("");
      setRuleBodyKeywords("");
      setRuleCategory("");
      setSaved({
        labels: 0,
        rules: res.rules.length,
        offers: res.rules.map((r) => ({ slug: r.category, match: r.match })),
      });
    },
    onError: (e) => setError(saveFailure(e)),
  });

  // How much mail the rule would match, a moment after typing stops.
  const typedMatches =
    senders.bad.length === 0 && formMatches().length > 0 ? JSON.stringify(formMatches()) : "";
  const [countFor, setCountFor] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setCountFor(typedMatches), 500);
    return () => clearTimeout(timer);
  }, [typedMatches]);
  const countQ = useQuery({
    queryKey: ["email", "own-count", countFor],
    queryFn: async () => {
      let total = 0;
      for (const match of JSON.parse(countFor) as RuleItem["match"][]) {
        const res = await countMail(client, match);
        if (res.total === null) return null;
        total += res.total;
      }
      return total;
    },
    enabled: countFor !== "",
    retry: false,
  });
  const counted = countFor === typedMatches && countFor !== "" ? countQ.data : null;

  const reclassifyM = useMutation({
    mutationFn: (slug: string) => reclassify(client, slug),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["email-labels"] });
      setError(null);
      const what = r.slug === UNSURE ? "unsure mail" : labelFor(r.slug);
      notifyDone(`Re-sorted ${what}: ${r.moved} moved of ${r.scanned} checked.`);
    },
    onError: onErr,
  });

  const loadError = useMemo(() => {
    const e = taxQ.error ?? rulesQ.error;
    return e ? describeError(e, { action: "load your labels" }) : null;
  }, [taxQ.error, rulesQ.error]);

  if (taxQ.isPending || rulesQ.isPending) return (
      <LoadingPlaceholder label="Loading your labels…">
        <SkeletonText lines={6} />
      </LoadingPlaceholder>
    );
  if (taxQ.isError || rulesQ.isError) {
    return (
      <ErrorState
        message={loadError?.message ?? "Lumogis couldn't load your labels."}
        details={loadError?.details}
        onRetry={() => {
          void taxQ.refetch();
          void rulesQ.refetch();
        }}
      />
    );
  }

  const items: CategoryItem[] = taxQ.data?.categories ?? [];
  const rules: RuleItem[] = rulesQ.data?.rules ?? [];
  const categories = items.filter((c) => !c.parent);
  const labelsOf = (category: string) =>
    items.filter((c) => c.parent === category && c.slug !== UNSURE);

  function labelFor(slug: string): string {
    return items.find((c) => c.slug === slug)?.label ?? slug;
  }

  const newSlug = (name: string) =>
    labelSlug(
      name,
      items.map((c) => c.slug),
    );

  const addCategory = (e: FormEvent) => {
    e.preventDefault();
    const label = newCategory.trim();
    if (!label) return;
    taxM.mutate({ categories: [{ slug: newSlug(label), label, parent: "" }] });
    setNewCategory("");
  };

  const saveEditing = (e: FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    const { kind, slug } = editing;
    const value = editing.value.trim();
    // An empty hint goes back to the built-in words.
    if (!value && kind !== "hint") return;
    if (kind === "add") {
      taxM.mutate({ categories: [{ slug: newSlug(value), label: value, parent: slug }] });
    } else {
      const field = kind === "name" ? "label" : kind === "hint" ? "hint" : "parent";
      taxM.mutate({ categories: [{ slug, [field]: value }] });
    }
    setEditing(null);
  };

  const addRule = (e: FormEvent) => {
    e.preventDefault();
    setSaved(null);
    const matches = formMatches();
    if (senders.bad.length || !ruleCategory || !matches.length) return;
    addRuleM.mutate(matches.map((match) => ({ match, slug: ruleCategory })));
  };

  const doConfirm = () => {
    if (!confirm) return;
    if (confirm.kind === "off") taxM.mutate({ categories: [{ slug: confirm.category.slug, enabled: false }] });
    if (confirm.kind === "delete") taxM.mutate({ deletes: [confirm.category.slug] });
    if (confirm.kind === "delete-rule") rulesM.mutate(confirm.rule.rule_id);
    setConfirm(null);
  };

  const editForm = (c: CategoryItem) => {
    if (editing?.slug !== c.slug) return null;
    const set = (value: string) => setEditing({ ...editing, value });
    const name = {
      name: `Rename ${c.label}`,
      hint: `What belongs in ${c.label}`,
      move: `Move ${c.label} to`,
      add: `New label in ${c.label}`,
    }[editing.kind];
    const targets = categories.filter((t) => t.enabled && t.slug !== c.parent);
    return (
      <form className="flex w-full flex-wrap items-center gap-2" onSubmit={saveEditing}>
        {editing.kind === "move" ? (
          <Select
            items={targets.map((t) => ({ value: t.slug, label: t.label }))}
            value={editing.value}
            onValueChange={(v) => set(String(v ?? ""))}
          >
            <SelectTrigger aria-label={name} className="min-w-0 flex-1 basis-48">
              <SelectValue placeholder="Choose a category" />
            </SelectTrigger>
            <SelectContent>
              {targets.map((t) => (
                <SelectItem key={t.slug} value={t.slug}>
                  {t.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : (
          <Input
            aria-label={name}
            placeholder={editing.kind === "add" ? "For example, Receipts" : undefined}
            maxLength={editing.kind === "hint" ? MAX_DESCRIPTION : 64}
            value={editing.value}
            autoFocus
            onChange={(e) => set(e.target.value)}
            className="min-w-0 flex-1 basis-48"
          />
        )}
        <Button type="submit" size="sm">
          {editing.kind === "move" ? "Move" : editing.kind === "add" ? "Add label" : "Save"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(null)}>
          Cancel
        </Button>
      </form>
    );
  };

  /** One category or label: its name, what belongs there, and its menu. */
  const row = (c: CategoryItem, actions: RowAction[]) => (
    <div className="flex min-h-12 flex-wrap items-center gap-2 py-1.5">
      <div className="min-w-0 flex-1">
        <span
          className={[
            "text-sm",
            c.parent ? "" : "font-semibold",
            c.enabled ? "" : "text-muted-foreground",
          ].join(" ")}
        >
          {c.label}
        </span>
        {c.hint ? (
          <p className="m-0 text-xs text-muted-foreground first-letter:uppercase">{c.hint}</p>
        ) : null}
        {c.slug === PEOPLE_CATEGORY ? (
          <p className="m-0 text-xs text-muted-foreground">
            Mail Lumogis isn't sure about goes here too.
          </p>
        ) : null}
      </div>
      {c.is_custom ? <Badge variant="secondary">Your own</Badge> : null}
      {!c.enabled ? <Badge variant="outline">Off</Badge> : null}
      <RowActions label={`Actions for ${c.label}`} items={actions} />
      {editForm(c)}
    </div>
  );

  const rename = (c: CategoryItem): RowAction => ({
    label: "Rename",
    onSelect: () => setEditing({ kind: "name", slug: c.slug, value: c.label }),
  });
  const hint = (c: CategoryItem): RowAction => ({
    label: "What belongs here",
    onSelect: () => setEditing({ kind: "hint", slug: c.slug, value: c.hint }),
  });
  const onOff = (c: CategoryItem): RowAction => ({
    label: c.enabled ? "Turn off" : "Turn on",
    onSelect: () =>
      c.enabled
        ? setConfirm({ kind: "off", category: c })
        : taxM.mutate({ categories: [{ slug: c.slug, enabled: true }] }),
  });
  const remove = (c: CategoryItem, label: string): RowAction => ({
    label,
    destructive: true,
    onSelect: () => setConfirm({ kind: "delete", category: c }),
  });

  const categoryActions = (c: CategoryItem): RowAction[] => [
    rename(c),
    hint(c),
    {
      label: "Add a label",
      disabled: !c.enabled,
      onSelect: () => setEditing({ kind: "add", slug: c.slug, value: "" }),
    },
    // People is always on: mail Lumogis isn't sure about needs a place.
    ...(c.slug === PEOPLE_CATEGORY
      ? [{ label: "Re-sort unsure mail", onSelect: () => reclassifyM.mutate(UNSURE) }]
      : c.is_custom
        ? [...(c.enabled ? [] : [onOff(c)]), remove(c, "Remove")]
        : [onOff(c)]),
  ];

  const labelActions = (c: CategoryItem): RowAction[] => [
    rename(c),
    hint(c),
    {
      label: "Move to another category",
      onSelect: () => setEditing({ kind: "move", slug: c.slug, value: "" }),
    },
    onOff(c),
    { label: "Re-sort old mail", disabled: !c.enabled, onSelect: () => reclassifyM.mutate(c.slug) },
    ...(c.is_custom ? [remove(c, "Delete")] : []),
  ];

  const ruleGroups = categories
    .filter((c) => c.enabled)
    .map((c) => ({ category: c, options: [c, ...labelsOf(c.slug).filter((l) => l.enabled)] }));

  const confirmText = () => {
    if (!confirm) return "";
    if (confirm.kind === "delete-rule") {
      return `${confirm.sentence}. Mail it already sorted stays where it is.`;
    }
    const c = confirm.category;
    const back = confirm.kind === "off" ? " Turning it on again doesn't move that mail back." : "";
    return c.parent
      ? `Mail with this label stays in ${labelFor(c.parent)}.${back}`
      : `Its mail moves to ${labelFor(PEOPLE_CATEGORY)}, where mail goes when Lumogis isn't sure.${back}`;
  };
  const deleteWord = confirm?.kind === "delete" && !confirm.category.parent ? "Remove" : "Delete";

  return (
    <div className="flex flex-col gap-2">
      <ErrorAlert error={error} />

      <OwnWordsBox items={items} />

      <LabelSuggestions items={items} />

      <PageSection
        title="Your categories"
        description="Every mail is in one category. Labels sort it further inside a category. Your rules come first, then the AI at home."
        info="What belongs here helps the AI at home choose. Open a menu to rename, add labels or turn something off."
      >
        <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
          {categories.map((c) => (
            <li key={c.slug} data-slug={c.slug} className="py-1">
              {row(c, categoryActions(c))}
              {labelsOf(c.slug).length > 0 ? (
                <ul role="list" className="m-0 ml-1 list-none border-l-2 pl-3">
                  {labelsOf(c.slug).map((l) => (
                    <li key={l.slug} data-slug={l.slug}>
                      {row(l, labelActions(l))}
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      </PageSection>

      <PageSection
        title="Add a category"
        description="Most things fit as a label inside a category. Add a category if you want a fifth kind of mail."
      >
        <form className="flex flex-wrap items-end gap-2" onSubmit={addCategory}>
          <div className="flex min-w-0 flex-1 basis-56 flex-col gap-1.5">
            <Label htmlFor="new-category-name">Category name</Label>
            <Input
              id="new-category-name"
              maxLength={64}
              value={newCategory}
              onChange={(e) => setNewCategory(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={!newCategory.trim() || taxM.isPending}>
            Add category
          </Button>
        </form>
      </PageSection>

      <PageSection
        title="Rules"
        description="A rule puts mail into a category or label by who sent it, or by a word in its subject or message text."
        info="Rules on message text only work for mailboxes that keep full messages, and on very large syncs they may be skipped. When you re-sort old mail, only subject rules run again."
      >
        {rules.length === 0 ? (
          <p className="m-0 text-sm text-muted-foreground">No rules yet. Add one below.</p>
        ) : (
          <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
            {rules.map((r) => {
              const sentence = ruleSentence(r.match, labelFor(r.category));
              return (
                <li key={r.rule_id} data-rule={r.rule_id} className="flex min-h-12 flex-wrap items-center gap-2 py-1.5">
                  <span className="min-w-0 flex-1 text-sm">
                    {sentence}
                    {r.rule_id.startsWith("moved_") ? (
                      <span className="block text-xs text-muted-foreground">
                        Made when you moved a mail
                      </span>
                    ) : null}
                  </span>
                  {!r.enabled ? <Badge variant="outline">Off</Badge> : null}
                  {r.category_disabled ? <Badge variant="destructive">Turned off</Badge> : null}
                  <RowActions
                    label={`Actions for rule: ${sentence}`}
                    items={[
                      { label: r.enabled ? "Turn off" : "Turn on", onSelect: () => switchM.mutate(r) },
                      { label: "Delete rule", destructive: true, onSelect: () => setConfirm({ kind: "delete-rule", rule: r, sentence }) },
                    ]}
                  />
                </li>
              );
            })}
          </ul>
        )}

        <form className="mt-4 grid gap-3 border-t pt-4 sm:grid-cols-2" onSubmit={addRule}>
          <h3 className="m-0 text-sm font-semibold sm:col-span-2">Add a rule</h3>
          <div className="flex flex-col gap-1.5 sm:col-span-2">
            <Label htmlFor="rule-sender">Sender</Label>
            <Input
              id="rule-sender"
              placeholder="office@school.example, school.example"
              autoCapitalize="none"
              aria-describedby="rule-sender-note"
              aria-invalid={senders.bad.length > 0 || undefined}
              value={ruleSender}
              onChange={(e) => setRuleSender(e.target.value)}
            />
            <p id="rule-sender-note" role="status" className="m-0 text-xs text-muted-foreground">
              {senders.bad.length > 0
                ? `Not an address: ${senders.bad.join(", ")}`
                : typeof counted === "number"
                  ? `${counted} ${counted === 1 ? "mail you already have matches" : "mails you already have match"} this.`
                  : ""}
            </p>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-subject">Subject contains</Label>
            <Input
              id="rule-subject"
              placeholder="invoice, receipt"
              value={ruleKeywords}
              onChange={(e) => setRuleKeywords(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-body">Message text contains</Label>
            <Input
              id="rule-body"
              placeholder="field trip"
              value={ruleBodyKeywords}
              onChange={(e) => setRuleBodyKeywords(e.target.value)}
            />
          </div>
          <p className="m-0 text-xs text-muted-foreground sm:col-span-2">Separate several words with commas.</p>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-label">Put it in</Label>
            <Select
              items={ruleGroups.flatMap((g) => g.options.map((o) => ({ value: o.slug, label: o.label })))}
              value={ruleCategory}
              onValueChange={(v) => setRuleCategory(String(v ?? ""))}>
              <SelectTrigger id="rule-label" aria-label="Rule label" className="w-full">
                <SelectValue placeholder="Choose where" />
              </SelectTrigger>
              <SelectContent>
                {ruleGroups.map(({ category, options }) => (
                  <SelectGroup key={category.slug}>
                    <SelectLabel>{category.label}</SelectLabel>
                    {options.map((o) => (
                      <SelectItem key={o.slug} value={o.slug} className={o.parent ? "pl-4" : ""}>
                        {o.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-end">
            <Button
              type="submit"
              disabled={
                (!ruleSender.trim() && !ruleKeywords.trim() && !ruleBodyKeywords.trim()) ||
                senders.bad.length > 0 ||
                !ruleCategory ||
                rulesM.isPending ||
                addRuleM.isPending
              }
            >
              Add rule
            </Button>
          </div>
        </form>
        {saved ? (
          <SavedResult
            key={addRuleM.submittedAt}
            saved={saved}
            items={items}
            onClose={() => setSaved(null)}
          />
        ) : null}
      </PageSection>

      <AlertDialog open={confirm !== null} onOpenChange={(open) => (open ? undefined : setConfirm(null))}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirm?.kind === "off"
                ? `Turn off ${confirm.category.label}?`
                : confirm?.kind === "delete"
                  ? `${deleteWord} ${confirm.category.label}?`
                  : "Delete this rule?"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirmText()}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction variant={confirm?.kind === "off" ? "default" : "destructiveSolid"} onClick={doConfirm}>
              {confirm?.kind === "off" ? "Turn off" : deleteWord}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function stripResponseFields(r: RuleItem): RuleItem {
  // category_disabled is response-only; do not send it back on PUT (extra=forbid).
  const rest = { ...r };
  delete rest.category_disabled;
  return rest;
}
