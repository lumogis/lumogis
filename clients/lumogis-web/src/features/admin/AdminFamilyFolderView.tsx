// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Family folder (LUM-893): which library folder the household shares.
//
// Every save reads the setting again first and stops when it is not what the page showed,
// so an old page or a second tab cannot take "only me" marks away. `accept_replaced` and
// `drop_orphaned` can put private files into Family: each is sent only after a question.

import { notifyDone, notifySaved } from "@/copy/feedback";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import {
  FAMILY_FOLDER_QUERY_KEY,
  checkFamilyFolder,
  fetchFamilyFolder,
  saveFamilyFolder,
  type FamilyFolderPreview,
  type FamilyFolderSettings,
  type FamilyFolderUpdate,
  type OnlyMeFolder,
} from "../../api/familyFolder";
import { useShellState } from "../../api/meShell";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { describeError, errorCodeOf, type DescribedError } from "../../copy/errors";
import { formatDateTime } from "../../util/formatTimestamp";
import { documentsQueryKey } from "../documents/useDocuments";
import { FamilyFolderPicker, type PickerPurpose } from "./FamilyFolderPicker";
import {
  BACKUP_TEXT,
  BACKUP_TITLE,
  CHANGED_MEANWHILE,
  count,
  folderName,
  isWithin,
  markPath,
  orphanedQuestion,
  overlaps,
  ownMarkPaths,
  relativeName,
  removeMarkQuestion,
  replacedQuestion,
  settingSignature,
  shareSentence,
  statusSentence,
} from "./familyFolderCopy";

/** After an action: often, until a new check is done, for two minutes at most. */
const AFTER_ACTION_POLL_MS = 5000;
const AFTER_ACTION_MS = 2 * 60 * 1000;
/** Whatever else needs attention can end without the page doing anything. */
const WAITING_POLL_MS = 30_000;
const TOUCH = "pointer-coarse:min-h-[44px]";

function plain(message: string): DescribedError {
  return { message, details: null, code: null, status: null };
}

/** How many documents a save could not take out of Family, from the 503 body. */
function remainingOf(err: unknown): number | null {
  if (errorCodeOf(err) !== "family_leave_incomplete") return null;
  try {
    const body = JSON.parse((err as { detail: string }).detail) as {
      detail?: { remaining?: number };
    };
    return body.detail?.remaining ?? 0;
  } catch {
    return 0;
  }
}

export function AdminFamilyFolderView(): JSX.Element {
  const { client, user } = useAuth();
  const qc = useQueryClient();
  // Unknown names must not read as "nobody else".
  const familyWith = useShellState()?.family_with ?? undefined;
  const { confirm, dialog } = useConfirm();
  /** Set by an action: the last check seen before it, and until when to ask often. */
  const watch = useRef<{ since: string | null; until: number } | null>(null);
  const q = useQuery({
    queryKey: FAMILY_FOLDER_QUERY_KEY,
    queryFn: () => fetchFamilyFolder(client),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (!status) return false;
      const w = watch.current;
      if (w && Date.now() < w.until) {
        if (status.last_checked_at === w.since || status.state === "scanning") {
          return AFTER_ACTION_POLL_MS;
        }
        watch.current = null;
      }
      return status.state === "ok" || status.state === "off" ? false : WAITING_POLL_MS;
    },
  });
  /** The setting as it was when the picker opened; null while it is closed. */
  const [picking, setPicking] = useState<{
    base: FamilyFolderSettings;
    purpose: PickerPurpose;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<DescribedError | null>(null);
  const [warning, setWarning] = useState<string | null>(null);

  const reset = () => {
    setError(null);
    setWarning(null);
  };
  const show = async (next: FamilyFolderSettings) => {
    await qc.cancelQueries({ queryKey: FAMILY_FOLDER_QUERY_KEY });
    qc.setQueryData(FAMILY_FOLDER_QUERY_KEY, next);
  };
  const reread = () => void qc.invalidateQueries({ queryKey: FAMILY_FOLDER_QUERY_KEY });

  const watchForCheck = () => {
    const seen = qc.getQueryData<FamilyFolderSettings>(FAMILY_FOLDER_QUERY_KEY);
    watch.current = {
      since: seen?.status.last_checked_at ?? null,
      until: Date.now() + AFTER_ACTION_MS,
    };
  };

  /** `base` is what the admin saw when they asked for the change. */
  const save = async (base: FamilyFolderSettings, body: FamilyFolderUpdate) => {
    reset();
    setBusy(true);
    const action = "save the family folder";
    try {
      const fresh = await fetchFamilyFolder(client);
      if (settingSignature(fresh) !== settingSignature(base)) {
        await show(fresh);
        setPicking(null);
        setError(plain(CHANGED_MEANWHILE));
        return;
      }
      watchForCheck();
      await show(await saveFamilyFolder(client, body));
      setPicking(null);
      notifySaved();
    } catch (err) {
      const remaining = remainingOf(err);
      if (remaining !== null) {
        setPicking(null);
        setWarning(
          `Saved, but ${count(remaining, "document")} can still be found in Family. Lumogis keeps trying.`,
        );
      } else {
        setError(describeError(err, { action, trustServerMessage: true }));
      }
      // It may have been saved all the same: show what is stored now.
      reread();
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: documentsQueryKey });
    }
  };

  const check = async (confirmRemovals: boolean) => {
    reset();
    setBusy(true);
    watchForCheck();
    try {
      await checkFamilyFolder(client, { confirmRemovals });
      notifyDone("Lumogis is checking the folder.");
    } catch (err) {
      setError(
        describeError(err, {
          action: "check the folder",
          codes: {
            no_library_folders:
              "Lumogis can't find the library folder. Check that the disk is connected.",
          },
        }),
      );
    } finally {
      setBusy(false);
      reread();
    }
  };

  /** Removes only when the number read right after "yes" is the one the question named. */
  const removeHeld = async () => {
    reset();
    const read = async () => {
      const fresh = await fetchFamilyFolder(client);
      await show(fresh);
      return fresh.status.held_removals;
    };
    try {
      let held = await read();
      while (held > 0) {
        const ok = await confirm({
          title: `Remove ${count(held, "document")} from the Library?`,
          description: "If a disk is not connected, connect it first and choose Check now.",
          confirmLabel: "Remove the documents",
        });
        if (!ok) return;
        const now = await read();
        if (now === held) {
          await check(true);
          return;
        }
        held = now;
      }
    } catch (err) {
      setError(describeError(err, { action: "remove the documents" }));
    }
  };

  const share = async (
    base: FamilyFolderSettings,
    preview: FamilyFolderPreview,
    onlyMe: string[],
  ) => {
    const folder = preview.path;
    const old = base.mode === "family" && base.path !== null && !isWithin(base.path, folder);
    // Your new marks are relative to the folder, stored ones full paths.
    const keeps = onlyMe.some((p) => !p.startsWith("/") || overlaps(p, folder));
    const ok = await confirm({
      title: "Share this folder with the family?",
      description: (
        <>
          <p className="m-0 break-words font-medium">{folderName(folder, base.candidates)}</p>
          {base.candidates.includes(folder) ? (
            <p className="m-0 mt-2">This is the whole library folder.</p>
          ) : null}
          <p className="m-0 mt-2">{shareSentence(preview, familyWith)}</p>
          {keeps ? <p className="m-0 mt-2">Folders you marked Only me stay with you.</p> : null}
          <p className="m-0 mt-2">Documents whose files are deleted also leave the Library.</p>
          {old ? (
            <p className="m-0 mt-2">
              Documents outside this folder leave Family, except those shared by hand.
            </p>
          ) : null}
          {old && base.status.state === "folder_missing" ? (
            <p className="m-0 mt-2">
              Lumogis can't find the old folder. If only its disk is off, connect it first, or its
              documents can also leave the Library.
            </p>
          ) : null}
        </>
      ),
      confirmLabel: "Share this folder",
      destructive: false,
    });
    if (ok) await save(base, { mode: "family", path: folder, only_me: onlyMe });
  };

  const stopSharing = async (base: FamilyFolderSettings) => {
    const ok = await confirm({
      title: "Stop sharing the folder?",
      description: `The documents leave Family at once, except those shared by hand. They all stay in the Library of ${base.owner?.label ?? "their owner"}.`,
      confirmLabel: "Stop sharing",
    });
    if (ok) await save(base, { mode: "private" });
  };

  const keepPrivate = async (base: FamilyFolderSettings) => {
    const ok = await confirm({
      title: "Keep the library folder private?",
      description:
        "Lumogis then keeps the Library in step with the folder: documents whose files are deleted leave it, and a file that several members added stays once.",
      confirmLabel: "Keep it private",
      destructive: false,
    });
    if (ok) await save(base, { mode: "private" });
  };

  // Changes made outside the picker keep the mode as it is and send no folder.
  const modeOf = (s: FamilyFolderSettings) => (s.mode === "family" ? "family" : "private");

  /** Whether files of a mark could be seen in Family once it is gone. */
  const reachesFamily = (base: FamilyFolderSettings, path: string) =>
    base.mode === "family" && base.path !== null && overlaps(base.path, path);
  const nameOf = (base: FamilyFolderSettings, mark: OnlyMeFolder) =>
    relativeName(markPath(mark, base.path), base.candidates, base.path);
  const effectOf = (base: FamilyFolderSettings, marks: OnlyMeFolder[]) => ({
    shared: marks.some((m) => reachesFamily(base, markPath(m, base.path))),
    owner: base.owner,
    myId: user?.id,
  });

  const removeMark = async (base: FamilyFolderSettings, mark: OnlyMeFolder) => {
    const path = markPath(mark, base.path);
    const question = removeMarkQuestion(nameOf(base, mark), {
      missing: !mark.exists,
      ...effectOf(base, [mark]),
    });
    if (!(await confirm({ ...question }))) return;
    await save(base, { mode: modeOf(base), only_me: ownMarkPaths(base).filter((p) => p !== path) });
  };

  const takeReplaced = async (base: FamilyFolderSettings) => {
    const marks = base.only_me.filter((m) => m.mine && m.replaced);
    const ok = await confirm({
      title: "Use the new folder?",
      description: replacedQuestion(
        marks.map((m) => nameOf(base, m)),
        effectOf(base, marks),
      ),
      confirmLabel: "Yes, use it",
    });
    // The list goes along: the server only takes the folders that are named.
    if (ok)
      await save(base, { mode: modeOf(base), only_me: ownMarkPaths(base), accept_replaced: true });
  };

  const orphanLabel = (base: FamilyFolderSettings) =>
    base.mode === "family" ? "Let the family see these folders" : "Forget these folders";

  const dropOrphaned = async (base: FamilyFolderSettings) => {
    const marks = base.only_me.filter((m) => !m.owner_exists);
    const ok = await confirm({
      title: `${orphanLabel(base)}?`,
      description: orphanedQuestion(
        marks.map((m) => nameOf(base, m)),
        effectOf(base, marks),
      ),
      confirmLabel: orphanLabel(base),
    });
    if (ok) await save(base, { mode: modeOf(base), drop_orphaned: true });
  };

  const openPicker = (base: FamilyFolderSettings, purpose: PickerPurpose) => {
    reset();
    setPicking({ base, purpose });
  };

  const s = q.data;
  const decided = s !== undefined && s.mode !== "undecided";
  /** Yours that were renamed, moved or replaced: named and handled under the status. */
  const broken = s?.only_me.filter((m) => m.mine && (!m.exists || m.replaced)) ?? [];
  const otherMarks = s?.only_me.filter((m) => !broken.includes(m)) ?? [];
  const root = s && s.path !== null && s.candidates.length === 1 ? s.candidates[0] : undefined;

  return (
    <div data-testid="family-folder-page" className="min-w-0 max-w-full">
      <Alert role="note" className="mb-4" data-testid="family-folder-backup">
        <AlertDescription className="text-pretty">
          <strong>{BACKUP_TITLE}</strong> {BACKUP_TEXT}
        </AlertDescription>
      </Alert>

      {warning ? (
        <Alert role="alert" className="mb-4">
          <AlertDescription>{warning}</AlertDescription>
        </Alert>
      ) : null}
      {picking === null ? <ErrorAlert error={error} className="mb-4" /> : null}

      {q.isPending ? (
        <LoadingPlaceholder label="Loading the family folder…">
          <SkeletonText lines={4} />
        </LoadingPlaceholder>
      ) : null}
      {q.isError && !s ? (
        <ErrorState
          message="Lumogis couldn't load the family folder."
          details={describeError(q.error).details}
          onRetry={() => void q.refetch()}
        />
      ) : null}

      {s && picking !== null ? (
        <FamilyFolderPicker
          base={picking.base}
          purpose={picking.purpose}
          familyWith={familyWith}
          busy={busy}
          error={error}
          onShare={(preview, onlyMe) => void share(picking.base, preview, onlyMe)}
          onMark={(onlyMe) =>
            void save(picking.base, { mode: modeOf(picking.base), only_me: onlyMe })
          }
          onCancel={() => {
            reset();
            setPicking(null);
          }}
        />
      ) : null}

      {s && picking === null ? (
        <>
          {decided ? (
            <PageSection title="Status">
              <p
                role="status"
                className="m-0 text-sm font-semibold"
                data-testid="family-folder-state"
              >
                {statusSentence(
                  s,
                  broken.map((m) => nameOf(s, m)),
                )}
              </p>
              {broken.map((mark) => (
                <div key={mark.path} className="mt-2" data-testid="only-me-broken">
                  <p className="m-0 text-sm break-words">
                    <span className="font-medium">{nameOf(s, mark)}</span>
                    {": "}
                    {mark.replaced
                      ? "There is a new folder of this name. Is it the one to keep to yourself?"
                      : "It was renamed, moved or deleted."}
                  </p>
                  <div className="mt-1 flex flex-wrap gap-2">
                    {mark.replaced ? (
                      <Button
                        type="button"
                        size="sm"
                        className={TOUCH}
                        disabled={busy}
                        onClick={() => void takeReplaced(s)}
                      >
                        Yes, use it
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className={TOUCH}
                      disabled={busy}
                      onClick={() => openPicker(s, "mark")}
                    >
                      Choose the renamed folder
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className={TOUCH}
                      disabled={busy}
                      aria-label={`Remove ${nameOf(s, mark)}`}
                      onClick={() => void removeMark(s, mark)}
                    >
                      Remove
                    </Button>
                  </div>
                </div>
              ))}
              <div className="mt-1 text-sm text-muted-foreground">
                {s.status.last_checked_at ? (
                  <p className="m-0">Last checked {formatDateTime(s.status.last_checked_at)}.</p>
                ) : null}
                {s.mode === "family" ? (
                  <p className="m-0">{count(s.status.shared_documents, "document")} in Family.</p>
                ) : null}
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  className={TOUCH}
                  disabled={busy}
                  onClick={() => void check(false)}
                >
                  Check now
                </Button>
                {s.status.state === "removals_held" ? (
                  <Button
                    type="button"
                    variant="destructive"
                    className={TOUCH}
                    disabled={busy}
                    onClick={() => void removeHeld()}
                  >
                    Remove the documents
                  </Button>
                ) : null}
                {s.status.state === "owner_missing" ? (
                  <Button
                    type="button"
                    className={TOUCH}
                    disabled={busy}
                    onClick={() => void save(s, { mode: modeOf(s) })}
                  >
                    Save again
                  </Button>
                ) : null}
              </div>
            </PageSection>
          ) : null}

          <PageSection title="Folder">
            <p className="m-0 text-sm font-medium break-words" data-testid="family-folder-path">
              {s.path === null ? "No folder chosen" : folderName(s.path, s.candidates)}
            </p>
            {root !== undefined && isWithin(s.path!, root) ? (
              <p className="m-0 text-xs text-muted-foreground break-words">{root}</p>
            ) : null}
            {s.mode === "private" && s.path !== null ? (
              <p className="m-0 mt-1 text-sm text-muted-foreground">Not shared with the family.</p>
            ) : null}
            {s.mode === "undecided" ? (
              <p className="m-0 mt-1 text-sm text-muted-foreground">
                Your family can find and ask about the documents in the folder you choose. You can keep
                folders in it to yourself.
              </p>
            ) : null}
            <div className="mt-3 flex flex-wrap gap-2">
              <Button
                type="button"
                variant={s.mode === "family" ? "outline" : "default"}
                className={TOUCH}
                disabled={busy}
                onClick={() => openPicker(s, "share")}
              >
                {s.path === null ? "Choose folder" : "Change folder"}
              </Button>
              {s.mode === "undecided" ? (
                <Button
                  type="button"
                  variant="outline"
                  className={TOUCH}
                  disabled={busy}
                  onClick={() => void keepPrivate(s)}
                >
                  Keep it private
                </Button>
              ) : null}
              {s.mode === "family" ? (
                <Button
                  type="button"
                  variant="outline"
                  className={TOUCH}
                  disabled={busy}
                  onClick={() => void stopSharing(s)}
                >
                  Stop sharing the folder
                </Button>
              ) : null}
            </div>
          </PageSection>

          {otherMarks.length > 0 ? (
            <PageSection title="Only me folders">
              <ul className="m-0 flex list-none flex-col divide-y divide-border p-0">
                {otherMarks.map((mark) => (
                  <li
                    key={mark.path}
                    className="flex flex-col gap-1 py-2"
                    data-testid="only-me-mark"
                  >
                    <span className="text-sm font-medium break-words">{nameOf(s, mark)}</span>
                    <span className="text-xs text-muted-foreground">
                      {mark.mine
                        ? "Only you see this."
                        : mark.owner_exists
                          ? `Only ${mark.owner_label ?? "another admin"} sees this.`
                          : "Kept to an account that no longer exists."}
                      {!mark.exists && !mark.replaced ? " It was renamed, moved or deleted." : ""}
                    </span>
                    {mark.mine ? (
                      <span className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className={TOUCH}
                          disabled={busy}
                          aria-label={`Remove ${nameOf(s, mark)}`}
                          onClick={() => void removeMark(s, mark)}
                        >
                          Remove
                        </Button>
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
              {s.only_me.some((m) => !m.owner_exists) ? (
                <Button
                  type="button"
                  variant="outline"
                  className={`mt-2 ${TOUCH}`}
                  disabled={busy}
                  onClick={() => void dropOrphaned(s)}
                >
                  {orphanLabel(s)}
                </Button>
              ) : null}
            </PageSection>
          ) : null}
        </>
      ) : null}
      {dialog}
    </div>
  );
}
