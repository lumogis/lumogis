// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-645 / LUM-1146 — per-mailbox opt-in organization settings: one "file without
// asking" box per category, labels in the mailbox with the non-Gmail "may be
// invisible" steer, an apply-to-existing option, the folders, and a bulk undo.
// Everything defaults off and is reversible.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useAuth } from "../../auth/AuthProvider";
import { ApiError } from "../../api/client";
import { getTaxonomy } from "../../api/meEmailLabels";
import { NO_LOCAL_MODEL_LINE } from "../../copy/standardModel";
import {
  getEmailOrganize,
  getEmailOrganizeLog,
  FILED_AT_ONCE,
  PEOPLE_CATEGORY,
  setEmailOrganize,
  undoEmailOrganize,
  type UndoScope,
} from "../../api/emailSources";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { EmailFolders } from "./EmailFolders";
import { starvationWarning, type StarvationWarning } from "./externalConsumerWarning";

const UNDO_SCOPES: { value: UndoScope; label: string }[] = [
  { value: "all", label: "Labels and folder sorting" },
  { value: "folder", label: "Folder sorting only (move mail back to the inbox)" },
  { value: "label", label: "Labels only" },
];

export interface EmailOrganizeSettingsProps {
  sourceId: string;
  /** From the provider registry: does this provider display Lumogis labels? */
  labelVisible: boolean;
}

export function EmailOrganizeSettings({
  sourceId,
  labelVisible,
}: EmailOrganizeSettingsProps): JSX.Element {
  const { client } = useAuth();
  const [labelOn, setLabelOn] = useState(false);
  // "admin/*" is a whole category, a plain slug only that category or label.
  const [folderCats, setFolderCats] = useState<string[]>([]);
  // null = every category is labelled.
  const [labelCats, setLabelCats] = useState<string[] | null>(null);
  const [applyExisting, setApplyExisting] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  // LUM-729. Held as state rather than derived from the mutation error so that
  // changing any toggle clears it: an acknowledgement is of a specific
  // consequence, and carrying it across an edited request would acknowledge
  // something the user never saw.
  const [starvation, setStarvation] = useState<StarvationWarning | null>(null);
  const [undoScope, setUndoScope] = useState<UndoScope>("all");

  const taxQ = useQuery({
    queryKey: ["email-labels", "taxonomy"],
    queryFn: () => getTaxonomy(client),
  });
  const items = taxQ.data?.categories ?? [];
  const sortable = items.filter((c) => c.enabled && !c.is_protected);
  const categories = items.filter((c) => !c.parent && c.enabled);
  /** The category of a choice; People mail is never moved. */
  const categoryOf = (choice: string) => {
    const slug = choice.replace(/\/\*$/, "");
    if (slug === "other") return PEOPLE_CATEGORY;
    return items.find((c) => c.slug === slug)?.parent || slug;
  };
  const folders = folderCats.filter((c) => categoryOf(c) !== PEOPLE_CATEGORY);

  // Start from what is on, so that Save does not switch it off unseen.
  const qc = useQueryClient();
  const choicesKey = ["email-organize", sourceId];
  const choicesQ = useQuery({
    queryKey: choicesKey,
    queryFn: () => getEmailOrganize(client, sourceId),
  });
  const saved = choicesQ.data;
  // Only the choices: the count of old-folder mails changing must not undo edits.
  const savedChoices =
    saved &&
    JSON.stringify([
      saved.organize_label,
      saved.organize_label_categories,
      saved.organize_folder,
      saved.organize_folder_categories,
    ]);
  useEffect(() => {
    if (!savedChoices) return;
    const [label, labels, folder, folderList] = JSON.parse(savedChoices) as [
      boolean,
      string[] | null,
      boolean,
      string[],
    ];
    setLabelOn(label);
    setLabelCats(labels);
    setFolderCats(folder ? folderList : []);
    setStarvation(null);
  }, [savedChoices]);
  const refreshChoices = () => void qc.invalidateQueries({ queryKey: choicesKey });

  const onErr = (e: unknown) =>
    setMsg(e instanceof ApiError ? "Could not save. Try again." : "Failed");

  const saveM = useMutation({
    // `acknowledged` is a parameter, not state read at call time: the first
    // attempt must go WITHOUT it, and only the explicit "continue anyway" press
    // sends it. A component that always sent `true` would turn the gate into a
    // dismissible banner in JSON, which is the shape the design rejects.
    mutationFn: (acknowledged: boolean = false) =>
      setEmailOrganize(client, sourceId, {
        organize_label: labelOn,
        organize_folder: folders.length > 0,
        organize_folder_categories: folders,
        organize_label_categories: labelOn ? labelCats : null,
        apply_to_existing: applyExisting,
        ...(acknowledged ? { acknowledge_external_consumer: true } : {}),
      }),
    onSuccess: (r) => {
      refreshChoices();
      setStarvation(null);
      setMsg(
        r.apply_to_existing
          ? "Saved. Lumogis will organize new and existing mail over the next little while."
          : "Saved. Lumogis will organize new mail from now on.",
      );
    },
    onError: (e: unknown) => {
      const warn = starvationWarning(e);
      if (warn) {
        setStarvation(warn);
        setMsg(null);
        return;
      }
      onErr(e);
    },
  });

  const undoM = useMutation({
    mutationFn: (scope: UndoScope) => undoEmailOrganize(client, sourceId, scope),
    onSuccess: (r) => {
      refreshChoices();
      setMsg(
        r.scope === "folder"
          ? "Undo started. Lumogis is moving mail back to your inbox."
          : r.scope === "label"
            ? "Undo started. Lumogis is removing its labels."
            : "Undo started. Lumogis is removing its labels and moving mail back.",
      );
    },
    onError: onErr,
  });

  /** Any edit invalidates a warning shown for a different request — an
   *  acknowledgement is of a specific consequence. */
  const clearWarning = () => setStarvation(null);

  /** The alternative the warning offers, applied to the form. Labels do not move
   *  mail, so paperless keeps receiving everything — true on EVERY provider,
   *  because the label and move operations are independent server-side.
   *
   *  It does not save for the user: they should see what they are about to
   *  agree to before agreeing to it. */
  const useLabelsInstead = () => {
    setStarvation(null);
    setLabelOn(true);
    setFolderCats([]);
    setApplyExisting(false);
    setMsg("Switched to labels only. Press Save to apply.");
  };

  const logQ = useQuery({
    queryKey: ["email-organize-log", sourceId],
    queryFn: () => getEmailOrganizeLog(client, sourceId),
    enabled: false,
  });

  const toggleCat = (slug: string) => {
    clearWarning();
    setFolderCats((cur) =>
      cur.includes(slug) ? cur.filter((s) => s !== slug) : [...cur, slug],
    );
  };

  /** One category's box, and under it the narrower choices that are on. */
  const categoryChoice = (slug: string, name: string) => {
    if (slug === PEOPLE_CATEGORY) {
      return (
        <p key={slug} className="m-0 text-sm">
          {name}: <span className="text-muted-foreground">stays in your inbox</span>
        </p>
      );
    }
    const all = `${slug}/*`;
    const whole = folderCats.includes(all);
    // Also the saved ones, so that a box just cleared can be ticked again.
    const narrow = [...new Set([...(saved?.organize_folder_categories ?? []), ...folderCats])].filter(
      (c) => !c.endsWith("/*") && categoryOf(c) === slug,
    );
    return (
      <div key={slug} className="grid gap-2">
        <Label className="items-start">
          <Checkbox checked={whole} onCheckedChange={() => toggleCat(all)} />
          <span className="grid gap-0.5">
            {name}
            <span className="font-normal text-muted-foreground">
              {FILED_AT_ONCE.has(slug)
                ? "goes straight to its folder"
                : "filed when you mark it Done"}
            </span>
          </span>
        </Label>
        {!whole &&
          narrow.map((c) => (
            <Label key={c} className="ml-6 items-start">
              <Checkbox checked={folderCats.includes(c)} onCheckedChange={() => toggleCat(c)} />
              {c === slug
                ? `Only ${name} mail without a label`
                : `Only ${items.find((i) => i.slug === c)?.label ?? c}`}
            </Label>
          ))}
      </div>
    );
  };

  return (
    <section aria-labelledby="organize-heading" className="grid gap-4">
      <div>
        <h3 id="organize-heading" className="m-0 text-sm font-semibold">
          Organize my mailbox
        </h3>
        <p className="m-0 mt-1 text-sm text-muted-foreground">
          Let Lumogis apply what it has learned to your real mailbox. This is off by
          default and always reversible.
        </p>
        {/* Core says so: sorting runs on a model on this computer only. */}
        {saved?.no_model ? <p className="m-0 mt-1 text-sm text-destructive">{NO_LOCAL_MODEL_LINE}</p> : null}
      </div>

      {/* A question holds mail back, so it comes before the settings. */}
      <EmailFolders sourceId={sourceId} show="questions" />

      <fieldset data-testid="folder-categories" className="m-0 grid gap-3 rounded-lg border p-3">
        <legend className="px-1 text-sm font-medium">File without asking</legend>
        <p className="m-0 text-sm text-muted-foreground">
          Tick a category and Lumogis moves its mail into a folder in your mailbox.
        </p>
        {categories.map((c) => categoryChoice(c.slug, c.label))}
      </fieldset>

      <Label className="items-start">
        <Checkbox
          checked={labelOn}
          onCheckedChange={(on: boolean) => {
            clearWarning();
            setLabelOn(on);
          }}
        />
        Also show Lumogis's labels in my mailbox
      </Label>
      {labelOn && labelCats && (
        <fieldset data-testid="label-categories" className="m-0 grid gap-2 rounded-lg border p-3">
          <legend className="px-1 text-sm font-medium">Which labels to show</legend>
          {sortable.map((c) => (
            <Label key={c.slug} className="items-start">
              <Checkbox
                checked={labelCats.includes(c.slug)}
                onCheckedChange={() => {
                  clearWarning();
                  setLabelCats((cur) =>
                    cur?.includes(c.slug)
                      ? cur.filter((s) => s !== c.slug)
                      : [...(cur ?? []), c.slug],
                  );
                }}
              />
              {sortable.some((l) => l.parent === c.slug) ? `${c.label} mail without a label` : c.label}
            </Label>
          ))}
        </fieldset>
      )}
      {labelOn && !labelVisible && (
        <p role="note" data-testid="label-caveat" className="m-0 text-sm text-muted-foreground">
          Your mail provider may not <em>show</em> these labels in its own app. To see the
          sorting there, tick a category under “File without asking”.
        </p>
      )}

      <Label className="items-start">
        <Checkbox
          checked={applyExisting}
          onCheckedChange={(on: boolean) => {
            clearWarning();
            setApplyExisting(on);
          }}
        />
        Also apply to existing mail (not just new). Duplicates are skipped.
      </Label>

      {starvation && (
        <Alert data-testid="starvation-warning" aria-labelledby="starve-heading">
          <AlertTitle id="starve-heading">This will hide mail from paperless</AlertTitle>
          <AlertDescription className="grid gap-2">
            <p className="m-0">{starvation.message}</p>
            {/* Offered to EVERY provider. What matters for paperless is only that
                the message stays in the inbox, which labels-only guarantees
                everywhere — label and move are separate operations server-side. */}
            <p className="m-0" data-testid="starvation-alternative">
              {starvation.alternative}
            </p>
            {!labelVisible && (
              <p className="m-0" data-testid="starvation-label-caveat">
                On your provider you will not <em>see</em> the category on the message
                itself, but your documents keep arriving in paperless.
              </p>
            )}
            {/* Undo is a real recovery path and must not be oversold. */}
            <p className="m-0" data-testid="starvation-recovery">
              {starvation.recovery}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={useLabelsInstead}>
                Use labels instead
              </Button>
              <Button
                type="button"
                variant="outline"
                data-testid="starvation-continue"
                onClick={() => saveM.mutate(true)}
                disabled={saveM.isPending}
              >
                I understand, sort into folders anyway
              </Button>
              <Button type="button" variant="ghost" onClick={clearWarning}>
                Cancel
              </Button>
            </div>
          </AlertDescription>
        </Alert>
      )}

      {choicesQ.isError && !saved && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
          <span>Could not load your current choices.</span>
          <Button type="button" variant="outline" onClick={() => void choicesQ.refetch()}>
            Try again
          </Button>
        </div>
      )}

      <div className="flex flex-wrap items-end gap-3">
        <Button
          type="button"
          onClick={() => saveM.mutate(false)}
          disabled={saveM.isPending || !saved}
        >
          Save
        </Button>
      </div>

      <EmailFolders sourceId={sourceId} show="folders" />

      {/* LUM-729: the scope was hardcoded to "all", so the folder-only put-back
          — the recovery path for exactly the user this feature warns — was
          unreachable from the UI. A warning that implies recoverability beside
          a recovery path nobody can reach is a promise the product does not
          keep. */}
      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1.5">
          <Label id="undo-scope-label">What to undo</Label>
          <Select
            items={UNDO_SCOPES}
            value={undoScope}
            onValueChange={(v) => setUndoScope(v as UndoScope)}
          >
            <SelectTrigger aria-labelledby="undo-scope-label" className="w-full min-w-64 sm:w-auto">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {UNDO_SCOPES.map((o) => (
                <SelectItem key={o.value} value={o.value}>
                  {o.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <Button
          type="button"
          variant="outline"
          onClick={() => undoM.mutate(undoScope)}
          disabled={undoM.isPending}
        >
          Undo
        </Button>
        <Button type="button" variant="ghost" onClick={() => void logQ.refetch()}>
          Show activity
        </Button>
      </div>

      {msg && (
        <p role="status" data-testid="organize-save-msg" className="m-0 text-sm text-muted-foreground">
          {msg}
        </p>
      )}

      {/* LUM-729 follow-up: the undo sweep is bounded now, and a bound that gave
          up invisibly would be the same silent failure the warning above exists
          to stop. Shown with the activity log because that is where the
          un-reversed messages are listed. */}
      {logQ.data?.undo_gave_up_at && (
        <Alert variant="destructive" data-testid="undo-gave-up">
          <AlertDescription>
            Lumogis stopped trying to undo {logQ.data.undo_unreversed ?? 0} message
            {(logQ.data.undo_unreversed ?? 0) === 1 ? "" : "s"}. They could not be moved
            back, most likely because they were deleted or moved in your mail app.
            They stay where Lumogis put them. Organizing has resumed.
          </AlertDescription>
        </Alert>
      )}

      {logQ.data && (
        <ul data-testid="organize-log" className="m-0 grid gap-1 pl-5 text-sm">
          {logQ.data.entries.map((e, i) => (
            <li key={i}>
              {e.op === "label" ? "Labelled" : "Sorted"} → {e.target}
              {e.reversed_at ? " (undone)" : ""}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
