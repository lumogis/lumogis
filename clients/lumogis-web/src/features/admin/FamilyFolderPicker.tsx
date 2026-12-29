// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Choosing the family folder by opening folders (LUM-893): counts before anything is
// shared, and "Only me" marks, kept as full paths while the picker is open.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Folder } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  FAMILY_FOLDER_PREVIEW_KEY,
  previewFamilyFolder,
  type FamilyFolderPreview,
  type FamilyFolderSettings,
} from "../../api/familyFolder";
import { useAuth } from "../../auth/AuthProvider";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Label } from "../../components/ui/label";
import { describeError, type DescribedError } from "../../copy/errors";
import {
  NOT_IN_FOLDER,
  count,
  duplicatesSentence,
  filesSentence,
  folderName,
  isWithin,
  joinPath,
  markPath,
  onlyMeToSave,
  overlaps,
  ownMarkPaths,
  parentPath,
  previewSentence,
  relativeName,
  removeMarkQuestion,
} from "./familyFolderCopy";

/** "share" chooses the family folder; "mark" only changes your "only me" folders. */
export type PickerPurpose = "share" | "mark";

export interface FamilyFolderPickerProps {
  purpose: PickerPurpose;
  /** The setting as it was when the picker opened. */
  base: FamilyFolderSettings;
  familyWith: readonly string[] | undefined;
  busy: boolean;
  error: DescribedError | null;
  onShare: (preview: FamilyFolderPreview, onlyMe: string[]) => void;
  /** The stored folder stays; `onlyMe` is your complete list. */
  onMark: (onlyMe: string[]) => void;
  onCancel: () => void;
}

export function FamilyFolderPicker({
  purpose,
  base,
  familyWith,
  busy,
  error,
  onShare,
  onMark,
  onCancel,
}: FamilyFolderPickerProps): JSX.Element {
  const { client, user } = useAuth();
  const qc = useQueryClient();
  const { confirm, dialog } = useConfirm();
  const roots = base.candidates;
  const [open, setOpen] = useState<string | null>(() => {
    if (base.path !== null && roots.some((r) => isWithin(base.path!, r))) return base.path;
    return roots.length === 1 ? roots[0]! : null;
  });
  const stored = ownMarkPaths(base);
  const [selected, setSelected] = useState<string[]>(stored);

  // Answers are kept while the picker is open; the next visit counts again.
  useEffect(() => () => qc.removeQueries({ queryKey: FAMILY_FOLDER_PREVIEW_KEY }), [qc]);
  const preview = useQuery({
    queryKey: [...FAMILY_FOLDER_PREVIEW_KEY, open],
    queryFn: ({ signal }) => previewFamilyFolder(client, open!, signal),
    enabled: open !== null,
    staleTime: Infinity,
    retry: false,
  });
  // The line that names the open place takes the focus: after opening, Open and Up.
  const place = useRef<HTMLParagraphElement>(null);
  useEffect(() => place.current?.focus(), [open]);

  const missing = (path: string) =>
    base.only_me.some((m) => m.mine && !m.exists && markPath(m, base.path) === path);
  const unmark = async (path: string) => {
    const shared =
      (base.mode === "family" && base.path !== null && overlaps(base.path, path)) ||
      (purpose === "share" && open !== null && overlaps(open, path));
    const question = removeMarkQuestion(relativeName(path, roots, open), {
      missing: missing(path),
      shared,
      owner: base.owner,
      myId: user?.id,
    });
    if (stored.includes(path) && !(await confirm({ ...question }))) return;
    setSelected((prev) => prev.filter((p) => p !== path));
  };
  const others = base.only_me.filter((m) => !m.mine);

  const isRoot = open !== null && roots.includes(open);
  const up =
    open === null || (isRoot && roots.length < 2) ? undefined : isRoot ? null : parentPath(open);

  const data = preview.data;
  /** Only folders inside the family folder can be marked without choosing another one. */
  const markable = (full: string) =>
    purpose === "share" ||
    selected.includes(full) ||
    stored.includes(full) ||
    (base.path !== null && full !== base.path && isWithin(full, base.path));
  const onScreen = new Set(
    preview.isError ? [] : (data?.subfolders.map((s) => joinPath(data.path, s.name)) ?? []),
  );
  // Ticked boxes on screen say it already.
  const elsewhere = selected.filter((p) => !onScreen.has(p));
  // Marks a save of the open folder would keep: a new one outside it is left out.
  const kept = selected.filter(
    (s) => stored.includes(s) || (data && s !== data.path && isWithin(s, data.path)),
  );
  // Of a mark on a folder above, only the open folder's files are meant.
  const uncovered = !data
    ? []
    : stored
        .filter((p) => !selected.includes(p) && overlaps(p, data.path))
        .map((p) => (isWithin(data.path, p) ? data.path : p))
        .filter((p) => !kept.some((s) => isWithin(p, s)));
  const unmarked = [...new Set(uncovered)].map((p) => relativeName(p, roots, open));
  /** The folder a new mark has to lie in to be saved. */
  const target = purpose === "share" ? open : base.path;
  return (
    <div data-testid="family-folder-picker">
      <PageSection title={purpose === "share" ? "Choose a folder" : "Mark a folder Only me"}>
        <div className="flex flex-wrap items-center gap-2">
          {up !== undefined ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="pointer-coarse:min-h-[44px]"
              onClick={() => setOpen(up)}
            >
              Up
            </Button>
          ) : null}
          <p
            ref={place}
            tabIndex={-1}
            className="m-0 min-w-0 text-sm font-semibold break-words"
            data-testid="picker-place"
          >
            {open === null ? "Library folders" : folderName(open, roots)}
          </p>
        </div>
        {open !== null && roots.length === 1 && isRoot ? (
          <p className="m-0 mt-1 text-xs text-muted-foreground break-words">{open}</p>
        ) : null}

        {open === null ? (
          roots.length === 0 ? (
            <p className="m-0 mt-3 text-sm">
              Lumogis can&apos;t find the library folder. Check that the disk is connected.
            </p>
          ) : (
            <ul className="m-0 mt-3 flex list-none flex-col divide-y divide-border p-0">
              {roots.map((root) => (
                <li key={root} className="flex min-h-12 items-center gap-2 py-1.5">
                  <Folder aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                  <span className="min-w-0 flex-1 text-sm break-words">
                    {folderName(root, roots)}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="pointer-coarse:min-h-[44px]"
                    aria-label={`Open ${folderName(root, roots)}`}
                    onClick={() => setOpen(root)}
                  >
                    Open
                  </Button>
                </li>
              ))}
            </ul>
          )
        ) : preview.isError ? (
          <ErrorAlert
            className="mt-3"
            error={describeError(preview.error, {
              action: "look into this folder",
              trustServerMessage: true,
            })}
          />
        ) : !data ? (
          <LoadingPlaceholder label="Counting files…">
            <SkeletonText lines={3} />
          </LoadingPlaceholder>
        ) : (
          <>
            <p className="m-0 mt-3 text-sm" role="status" data-testid="picker-preview">
              {purpose === "share"
                ? previewSentence(data, familyWith, {
                    canMark: data.subfolders.length > 0,
                    unmarked,
                  })
                : filesSentence(data)}
            </p>
            {purpose === "share" && data.duplicates > 0 ? (
              <p className="m-0 mt-1 text-sm text-muted-foreground">
                {duplicatesSentence(data.duplicates)}
              </p>
            ) : null}
            {data.subfolders.length > 0 ? (
              <ul
                aria-label="Folders inside"
                className="m-0 mt-3 flex list-none flex-col divide-y divide-border p-0"
              >
                {data.subfolders.map((sub, index) => {
                  const full = joinPath(data.path, sub.name);
                  const id = `only-me-${index}`;
                  return (
                    <li
                      key={sub.name}
                      className="flex min-h-12 flex-wrap items-center gap-x-3 gap-y-1 py-1.5"
                    >
                      <Folder
                        aria-hidden="true"
                        className="size-4 shrink-0 text-muted-foreground"
                      />
                      <span className="flex min-w-0 flex-1 basis-48 flex-col">
                        <span className="text-sm font-medium break-words">{sub.name}</span>
                        {data.truncated ? null : (
                          <span className="text-xs text-muted-foreground">
                            {count(sub.files, "file")}
                          </span>
                        )}
                      </span>
                      <span className="ml-auto flex items-center gap-4">
                        {markable(full) ? (
                          <span className="flex items-center gap-2 pointer-coarse:min-h-[44px]">
                            <Checkbox
                              id={id}
                              aria-label={`Only me: ${sub.name}`}
                              checked={selected.includes(full)}
                              onCheckedChange={(c) =>
                                c === true
                                  ? setSelected((prev) => [...prev.filter((p) => p !== full), full])
                                  : void unmark(full)
                              }
                            />
                            <Label htmlFor={id} className="font-normal">
                              Only me
                            </Label>
                          </span>
                        ) : null}
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="pointer-coarse:min-h-[44px]"
                          aria-label={`Open ${sub.name}`}
                          onClick={() => setOpen(full)}
                        >
                          Open
                        </Button>
                      </span>
                    </li>
                  );
                })}
              </ul>
            ) : null}
          </>
        )}

        {elsewhere.length > 0 ? (
          <div className="mt-4" data-testid="picker-own-marks">
            <h3 className="m-0 text-sm font-semibold">Only you see these</h3>
            <ul className="m-0 mt-1 flex list-none flex-col divide-y divide-border p-0">
              {elsewhere.map((path) => (
                <li key={path} className="flex min-h-12 items-center gap-2 py-1.5">
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="text-sm break-words">{relativeName(path, roots, open)}</span>
                    {missing(path) ? (
                      <span className="text-xs text-muted-foreground">Not found</span>
                    ) : null}
                    {!stored.includes(path) &&
                    target !== null &&
                    (path === target || !isWithin(path, target)) ? (
                      <span className="text-xs text-warning">{NOT_IN_FOLDER}</span>
                    ) : null}
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="pointer-coarse:min-h-[44px]"
                    aria-label={`Remove ${relativeName(path, roots, open)}`}
                    onClick={() => void unmark(path)}
                  >
                    Remove
                  </Button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {others.length > 0 ? (
          <ul
            className="m-0 mt-3 flex list-none flex-col gap-1 p-0 text-sm text-muted-foreground"
            data-testid="picker-other-marks"
          >
            {others.map((m) => (
              <li key={m.path} className="break-words">
                {relativeName(markPath(m, base.path), roots, open)}:{" "}
                {m.owner_exists
                  ? `kept by ${m.owner_label ?? "another admin"}.`
                  : "Kept to an account that no longer exists."}
              </li>
            ))}
          </ul>
        ) : null}

        <ErrorAlert error={error} className="mt-3" />
        <div className="mt-4 flex flex-wrap gap-2">
          {purpose === "share" ? (
            <Button
              type="button"
              className="pointer-coarse:min-h-[44px]"
              disabled={busy || open === null || !data || preview.isError}
              onClick={() => onShare(data!, onlyMeToSave(selected, stored, data!.path))}
            >
              Share this folder
            </Button>
          ) : (
            <Button
              type="button"
              className="pointer-coarse:min-h-[44px]"
              disabled={busy}
              onClick={() => onMark(onlyMeToSave(selected, stored, base.path ?? ""))}
            >
              Save
            </Button>
          )}
          <Button
            type="button"
            variant="outline"
            className="pointer-coarse:min-h-[44px]"
            disabled={busy}
            onClick={onCancel}
          >
            Cancel
          </Button>
        </div>
      </PageSection>
      {dialog}
    </div>
  );
}
