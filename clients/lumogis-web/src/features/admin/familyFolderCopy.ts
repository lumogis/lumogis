// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The words and path handling of the Family folder page (LUM-893). Plain functions.

import type {
  FamilyFolderPreview,
  FamilyFolderSettings,
  OnlyMeFolder,
} from "../../api/familyFolder";
import { namesList } from "../../util/namesList";

export const BACKUP_TITLE = "The family folder is not in the Lumogis backup.";
export const BACKUP_TEXT =
  "Lumogis only reads these files and never changes them. Back up the folder yourself, for example to an external disk.";
export const CHANGED_MEANWHILE = "Someone changed this in the meantime. Look at it again.";
export const NOT_IN_FOLDER = "Not in the folder you are sharing";
export const NOBODY_ELSE =
  "Nobody else can see Family at the moment. People you invite will, unless you turn that off.";

export function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

// -- paths --------------------------------------------------------------------

export function isWithin(path: string, folder: string): boolean {
  return path === folder || path.startsWith(`${folder.replace(/\/+$/, "")}/`);
}

export function joinPath(folder: string, name: string): string {
  return `${folder.replace(/\/+$/, "")}/${name}`;
}

export function parentPath(path: string): string {
  return path.slice(0, path.lastIndexOf("/")) || "/";
}

/** A mark's full path: the server sends it relative to the family folder when inside it. */
export function markPath(mark: OnlyMeFolder, folder: string | null): string {
  return mark.path.startsWith("/") || folder === null ? mark.path : joinPath(folder, mark.path);
}

export function ownMarkPaths(settings: FamilyFolderSettings): string[] {
  return settings.only_me.filter((m) => m.mine).map((m) => markPath(m, settings.path));
}

/**
 * The `only_me` list to save: stored own marks as full paths, new ones relative to the
 * folder being saved. A new mark outside that folder is left out (the server refuses it).
 */
export function onlyMeToSave(
  selected: readonly string[],
  stored: readonly string[],
  folder: string,
): string[] {
  return selected.flatMap((path) => {
    if (stored.includes(path)) return [path];
    return path !== folder && isWithin(path, folder)
      ? [path.slice(folder.replace(/\/+$/, "").length + 1)]
      : [];
  });
}

/** What the admin saw: folder, mode and marks. A save goes ahead only when it still holds. */
export function settingSignature(s: FamilyFolderSettings): string {
  const marks = s.only_me
    .map((m) => JSON.stringify([markPath(m, s.path), m.mine, m.exists, m.replaced, m.owner_exists]))
    .sort();
  return JSON.stringify([s.mode, s.path, marks]);
}

/** One of the two is the other or lies in it. */
export function overlaps(a: string, b: string): boolean {
  return isWithin(a, b) || isWithin(b, a);
}

// -- names --------------------------------------------------------------------

function rootOf(path: string, roots: readonly string[]): string | undefined {
  return roots.filter((r) => isWithin(path, r)).sort((a, b) => b.length - a.length)[0];
}

function parts(path: string, root: string): string {
  return path.slice(root.replace(/\/+$/, "").length + 1).replaceAll("/", " / ");
}

/** "Library folder", "Library folder / Family"; with several the path tells them apart. */
export function folderName(path: string, roots: readonly string[]): string {
  const root = rootOf(path, roots);
  if (root === undefined) return path;
  const library = roots.length > 1 ? `Library folder ${root}` : "Library folder";
  return path === root ? library : `${library} / ${parts(path, root)}`;
}

/** The name below the library folder that is open (`at`); in another one, the whole name. */
export function relativeName(path: string, roots: readonly string[], at: string | null): string {
  const root = rootOf(path, roots);
  if (root === undefined || path === root) return folderName(path, roots);
  if (roots.length > 1 && (at === null || rootOf(at, roots) !== root)) {
    return folderName(path, roots);
  }
  return parts(path, root);
}

// -- questions ----------------------------------------------------------------

type Owner = FamilyFolderSettings["owner"];

/** What happens to the files of a mark that does not reach Family when it goes. */
const NOTHING_FOR_OTHERS = "Nothing changes for others while the folder isn't shared.";

function toOwner(owner: Owner, myId: string | undefined): string {
  return owner && owner.user_id !== myId
    ? `The library's owner, ${owner.label ?? "another account"}, gets its documents instead of you.`
    : NOTHING_FOR_OTHERS;
}

/** Taking away a stored mark is always asked first: it can put private files into Family. */
export function removeMarkQuestion(
  name: string,
  {
    missing,
    shared,
    owner,
    myId,
  }: { missing: boolean; shared: boolean; owner: Owner; myId: string | undefined },
) {
  const effect = shared ? "Files in it are shared with the family." : toOwner(owner, myId);
  const renamed = missing
    ? ` If you renamed the folder, mark it under its new name first${shared ? ", or its files are shared" : ""}.`
    : "";
  return {
    title: "Remove this mark?",
    description: `${name}. ${effect}${renamed}`,
    confirmLabel: "Remove the mark",
  };
}

export function replacedQuestion(
  names: readonly string[],
  { shared, owner, myId }: { shared: boolean; owner: Owner; myId: string | undefined },
): string {
  const first = `This counts for: ${namesList(names)}. If you renamed the old folder, cancel and mark that one first`;
  return shared ? `${first}, or its files are shared.` : `${first}. ${toOwner(owner, myId)}`;
}

export function orphanedQuestion(
  names: readonly string[],
  { shared, owner, myId }: { shared: boolean; owner: Owner; myId: string | undefined },
): string {
  const effect = shared
    ? "Their files are shared then."
    : owner && owner.user_id !== myId
      ? `The library's owner, ${owner.label ?? "another account"}, gets their documents.`
      : NOTHING_FOR_OTHERS;
  return `Their accounts no longer exist: ${namesList(names)}. ${effect}`;
}

// -- sentences ----------------------------------------------------------------

/** `broken` names your "only me" folders that were renamed, moved or replaced. */
export function statusSentence(s: FamilyFolderSettings, broken: readonly string[] = []): string {
  const { state, held_removals: held } = s.status;
  if (s.mode === "private" && ["ok", "off", "scanning", "folder_empty"].includes(state)) {
    const base = "The library folder is private.";
    return state === "scanning" ? `${base} Lumogis is checking it.` : base;
  }
  switch (state) {
    case "scanning":
      return "Lumogis is reading the folder. New documents appear bit by bit.";
    case "off":
      return "On, but Lumogis isn't watching for changes. Use Check now after you add or remove files.";
    case "folder_empty":
      return "No files Lumogis can read yet. Put a document in the folder. If it should have some already, check that its disk is connected.";
    case "folder_missing":
      return "Lumogis can't find the files. Check that the disk is connected. Nothing was removed. If the folder was renamed, choose it again.";
    case "only_me_missing":
      if (broken.length > 0) {
        return `${namesList(broken)} ${broken.length === 1 ? "was" : "were"} renamed or moved, so new files wait.`;
      }
      return "A folder kept to one person was renamed or moved, so new files wait.";
    case "removals_held": {
      const gone =
        held === 1
          ? "1 file is missing from the library folders. Lumogis kept its document until you decide."
          : `${count(held, "file")} are missing from the library folders. Lumogis kept their documents until you decide.`;
      return `${gone} If a disk is not connected, connect it first.`;
    }
    case "owner_missing":
      return "The account that looked after the library is gone, so nothing is updated. Save the folder again to take it over.";
    default:
      return "Family folder is on.";
  }
}

export const NO_FILES = "No files Lumogis can read here.";

function fileCount(preview: FamilyFolderPreview): string {
  return `${preview.truncated ? "More than " : ""}${count(preview.files, "file")}`;
}

export function filesSentence(preview: FamilyFolderPreview): string {
  return preview.files === 0 ? NO_FILES : `${fileCount(preview)}.`;
}

/**
 * The line above the subfolders when sharing. The number is the server's: it leaves out
 * the stored marks, so those taken away (`unmarked`) are named beside it.
 * `familyWith` is undefined while the names are unknown.
 */
export function previewSentence(
  preview: FamilyFolderPreview,
  familyWith: readonly string[] | undefined,
  { canMark, unmarked }: { canMark: boolean; unmarked: readonly string[] },
): string {
  const files = filesSentence(preview);
  if (familyWith !== undefined && familyWith.length === 0) return `${files} ${NOBODY_ELSE}`;
  if (preview.files === 0) return files;
  const who = familyWith === undefined ? "the family" : namesList(familyWith);
  const n = preview.becomes_visible;
  const less = canMark ? ", less those you mark Only me" : "";
  const also = `the files in ${namesList(unmarked)}, which you no longer keep to yourself`;
  if (n === 0 && unmarked.length > 0) {
    return `${files} Also visible to ${who}: ${also}.`;
  }
  let gain: string;
  if (n === 0) {
    gain = preview.truncated
      ? `Lumogis stopped counting, so more may become visible to ${who}.`
      : `Nothing new becomes visible to ${who}.`;
  } else if (preview.truncated) {
    gain = `More than ${count(n, "file")} ${n === 1 ? "becomes" : "become"} visible to ${who}${less}.`;
  } else {
    gain = `${n.toLocaleString("en-US")} more ${n === 1 ? "file becomes" : "files become"} visible to ${who}${less}.`;
  }
  return unmarked.length > 0 ? `${files} ${gain} Also ${also}.` : `${files} ${gain}`;
}

/** The first lines of the question before a folder is shared. */
export function shareSentence(
  preview: FamilyFolderPreview,
  familyWith: readonly string[] | undefined,
): string {
  const who = familyWith === undefined ? "Everyone who can see Family" : namesList(familyWith);
  const nobody = familyWith !== undefined && familyWith.length === 0;
  if (preview.files === 0) {
    return `${NO_FILES} ${nobody ? NOBODY_ELSE : `${who} will see the files you put here.`}`;
  }
  const files = `${fileCount(preview)} in this folder.`;
  return `${files} ${nobody ? NOBODY_ELSE : `${who} will see them.`}`;
}

export function duplicatesSentence(n: number): string {
  return n === 1
    ? "1 document that other members added from the same files is replaced by the family's copy."
    : `${count(n, "document")} that other members added from the same files are replaced by the family's copy.`;
}
