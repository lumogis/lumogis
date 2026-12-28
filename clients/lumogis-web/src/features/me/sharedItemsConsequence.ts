// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/** Shared projects are not in the list of shared items, so not in the count either. */
const PROJECTS = "A project you shared stays too, unless you stop sharing it on its page first.";

/** What happens to the items this member shared; `null` while the number is not known. */
export function sharedItemsConsequence(count: number | null): string {
  if (count === 0) return `You have not shared any documents, chats, notes or entries with the household. ${PROJECTS}`;
  const what =
    count === null
      ? "Anything you shared with the household stays"
      : count === 1
        ? "The 1 item you shared with the household stays"
        : `The ${count} items you shared with the household stay`;
  return `${what}, without your name. To remove an item, stop sharing it under Settings → Shared with the household before you delete your account. ${PROJECTS}`;
}
