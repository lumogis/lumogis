// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the words for the start-up AI model download. One pure function, three
// variants; the variant x state table in the LUM-1009 plan is its test oracle.
// Roles only: the public block carries no model names, so none is ever shown.

import type { ModelDownload, ModelDownloadItem } from "../api/setup";
import { formatBytes } from "../api/emailAttachments";
import { formatRetryAfter } from "../features/admin/secureAddressCopy";

export type ModelDownloadVariant = "card" | "banner" | "line";

export interface ModelDownloadView {
  visible: boolean;
  tone: "info" | "warning";
  title: string;
  lines: string[];
  /** Overall percent, or null for an indeterminate bar. Meaningful only while downloading. */
  percent: number | null;
  /** True when the state is `downloading` or `waiting_for_ollama`: show a bar (if any). */
  showBar: boolean;
  /** The failed notice carries a "What to check" link. */
  showHelpLink: boolean;
  ready: boolean;
}

const HIDDEN: ModelDownloadView = {
  visible: false,
  tone: "info",
  title: "",
  lines: [],
  percent: null,
  showBar: false,
  showHelpLink: false,
  ready: false,
};

export const TITLE_DOWNLOADING = "Lumogis is downloading its AI models";
export const TITLE_WAITING = "Lumogis is getting its AI engine ready.";
export const TITLE_FAILED = "The AI model could not be downloaded";
export const TITLE_DISK_FULL = "There is not enough free disk space for the AI model";
export const CREATE_NOW_LINE = "You can create the account now and look around while it finishes.";
export const SLOW_LINE = "This can take a while on a slow connection.";

const ROLE_LABEL = { search: "Search model", chat: "Chat model" } as const;

/** Overall percent only when every item that is not ready has a known total. */
export function overallPercent(items: readonly ModelDownloadItem[]): number | null {
  let done = 0;
  let total = 0;
  for (const it of items) {
    if (it.state === "ready") {
      // A model that was already present reports no bytes: it counts as nothing either way.
      done += it.bytes_total ?? 0;
      total += it.bytes_total ?? 0;
      continue;
    }
    if (it.bytes_total === null || it.bytes_total === undefined || it.bytes_total <= 0) return null;
    done += it.bytes_done ?? 0;
    total += it.bytes_total;
  }
  if (total <= 0) return null;
  return Math.min(100, Math.max(0, Math.round((100 * done) / total)));
}

function itemLine(role: "search" | "chat", items: readonly ModelDownloadItem[]): string | null {
  const mine = items.filter((i) => i.role === role);
  if (mine.length === 0) return null;
  const label = ROLE_LABEL[role];
  if (mine.every((i) => i.state === "ready")) return `${label}: ready`;
  const active = mine.find((i) => i.state === "downloading");
  if (active) {
    // Several extra models are summed into one "Chat model" line.
    const open = mine.filter((i) => i.state !== "ready");
    const done = open.reduce((n, i) => n + (i.bytes_done ?? 0), 0);
    const known = open.every((i) => i.bytes_total !== null && i.bytes_total !== undefined);
    if (known) {
      const total = open.reduce((n, i) => n + (i.bytes_total ?? 0), 0);
      return `${label}: ${formatBytes(done)} of ${formatBytes(total)}`;
    }
    return `${label}: ${formatBytes(done)} so far`;
  }
  if (mine.some((i) => i.state === "failed")) return `${label}: not downloaded yet`;
  return `${label}: waits for the search model`;
}

export function describeModelDownload(
  m: ModelDownload | null | undefined,
  opts: {
    variant: ModelDownloadVariant;
    isAdmin: boolean;
    /** The tour's Done step says "Chat is ready."; the chat empty region says nothing. */
    announceReady?: boolean;
  },
): ModelDownloadView {
  if (!m) return HIDDEN;
  const { variant, isAdmin } = opts;
  const items = m.items ?? [];

  switch (m.state) {
    case "checking":
      if (variant === "card") {
        return { ...HIDDEN, visible: true, title: "Getting ready…", lines: [] };
      }
      return HIDDEN;

    case "waiting_for_ollama":
      if (variant === "banner") return { ...HIDDEN, visible: true, title: TITLE_WAITING };
      if (variant === "line") return { ...HIDDEN, visible: true, title: TITLE_WAITING };
      return {
        ...HIDDEN,
        visible: true,
        title: TITLE_WAITING,
        lines: ["This usually takes under a minute."],
      };

    case "downloading": {
      const secondsLine =
        m.seconds_left !== null && m.seconds_left !== undefined
          ? `Chat will be ready ${formatRetryAfter(m.seconds_left)}.`
          : null;
      if (variant === "line") {
        return {
          ...HIDDEN,
          visible: true,
          title: secondsLine ?? "The chat model is still downloading.",
        };
      }
      const percent = overallPercent(items);
      if (variant === "banner") {
        return {
          ...HIDDEN,
          visible: true,
          title: TITLE_DOWNLOADING,
          lines: secondsLine ? [secondsLine] : [],
          percent,
          showBar: true,
        };
      }
      const lines = [itemLine("search", items), itemLine("chat", items)].filter(
        (l): l is string => l !== null,
      );
      lines.push(secondsLine ?? SLOW_LINE);
      lines.push(CREATE_NOW_LINE);
      return { ...HIDDEN, visible: true, title: TITLE_DOWNLOADING, lines, percent, showBar: true };
    }

    case "ready": {
      if (variant === "line" && opts.announceReady) {
        // Done step: name only the roles present.
        const hasChat = items.some((i) => i.role === "chat");
        return {
          ...HIDDEN,
          visible: true,
          ready: true,
          title: hasChat ? "Chat is ready." : "Search is ready.",
        };
      }
      return { ...HIDDEN, ready: true };
    }

    case "failed": {
      // Members cannot fix it; only the admin (and the future admin on the setup page) sees it.
      if (variant !== "card" && !isAdmin) return HIDDEN;
      const diskFull = m.reason === "disk_full";
      const title = diskFull ? TITLE_DISK_FULL : TITLE_FAILED;
      if (variant === "line") return { ...HIDDEN, visible: true, tone: "warning", title };
      const line = diskFull
        ? "Free some space on the computer that runs Lumogis. Lumogis tries again in a few minutes."
        : "Lumogis tries again in a few minutes.";
      return {
        ...HIDDEN,
        visible: true,
        tone: "warning",
        title,
        lines: [line],
        showHelpLink: true,
      };
    }
  }
  return HIDDEN;
}
