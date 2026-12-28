// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Apps (LUM-1061): the words for each part's status.

import type { AdminAppPart, AppPartId } from "../../api/adminApps";

const PAGE_OF_CHANGE: Partial<Record<AppPartId, string>> = { web_search: "Web search", text_cleaner: "Text cleaner" };

/** The status words for one part. */
export function statusWords(part: AdminAppPart): string {
  switch (part.status) {
    case "on":
      return "On";
    case "set_up": {
      const n = part.members_set_up ?? 0;
      return `Set up by ${n} member${n === 1 ? "" : "s"}`;
    }
    case "not_set_up":
      return "Not set up yet";
    case "not_installed":
      return "Not installed on this server";
    case "changing":
      return `Changing… (see ${PAGE_OF_CHANGE[part.id] ?? "Knowledge graph"})`;
    case "needs_attention":
      return "Needs attention";
    default:
      return part.status;
  }
}
