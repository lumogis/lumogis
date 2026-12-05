// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Turn the open chat into a document (LUM-1014): Markdown or plain text, built in the browser
// from the shown path. No network call and no DOM. Never exports thinking, steps, source
// snippets, document ids or file paths: a source is its display name, a file is its name.
// The builders are pure; `exportChatFile` (LUM-1047, moved here from ExportMenu) also
// downloads the result from the browser, and is the only part that touches the DOM.

import type { ConversationMessage } from "../../api/conversations";
import type { ModelDescriptor } from "../../api/models";
import { downloadBlob } from "../../lib/downloadBlob";
import { modelLabel } from "./answerMeta";
import { formatPages, sourceItems, type SourceItem } from "./sourceNames";

export interface ExportMessage {
  role: "user" | "assistant" | "system";
  content: string;
  model?: string | null;
  status: string;
  cutOff: boolean;
  /** Display names (with pages), already formatted. */
  sources: string[];
  /** Display names of the files attached to a question. */
  attachments: string[];
}

export interface ChatExportInput {
  title: string;
  exportedAt: Date;
  messages: ExportMessage[];
  modelLabel: (id: string | null | undefined) => string | null;
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function stamp(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** The note after an answer: stopped, cut off, or "no answer" for an empty failed one. */
function marker(m: ExportMessage, markdown: boolean): string {
  if (m.role !== "assistant") return "";
  const wrap = (s: string): string => (markdown ? ` _(${s})_` : ` (${s})`);
  if (m.content.trim() === "" && m.status === "error") return markdown ? "_(no answer)_" : "(no answer)";
  if (m.status === "stopped") return wrap("stopped");
  if (m.cutOff) return wrap("cut off");
  return "";
}

function block(m: ExportMessage, input: ChatExportInput, markdown: boolean): string {
  const label = input.modelLabel(m.model ?? null);
  let header: string;
  if (m.role === "user") header = markdown ? "## You" : "You:";
  else if (m.role === "system") header = markdown ? "## Context" : "Context:";
  else if (markdown) header = `## Lumogis \u00b7 ${label ?? "Lumogis"}`;
  else header = `Lumogis (${label ?? "Lumogis"}):`;
  const note = marker(m, markdown);
  const body = m.content.trim() === "" && note !== "" ? note.trim() : `${m.content}${note}`;
  const parts = [`${header}\n${body}`];
  if (m.attachments.length > 0) parts.push(`Attached: ${m.attachments.join(", ")}`);
  if (m.sources.length > 0) parts.push(`Sources: ${m.sources.join(", ")}`);
  return parts.join("\n\n");
}

export function chatToMarkdown(input: ChatExportInput): string {
  const head = [`# ${input.title}`, `_Exported from Lumogis on ${stamp(input.exportedAt)} (local time)_`];
  return `${[...head, ...input.messages.map((m) => block(m, input, true))].join("\n\n")}\n`;
}

export function chatToText(input: ChatExportInput): string {
  const head = [input.title, `Exported from Lumogis on ${stamp(input.exportedAt)} (local time)`];
  return `${[...head, ...input.messages.map((m) => block(m, input, false))].join("\n\n")}\n`;
}

/** A file name from a chat title: no path or reserved characters, at most 80 characters, `chat` if empty. */
export function exportFileName(title: string, ext: "md" | "txt"): string {
  // eslint-disable-next-line no-control-regex
  const cleaned = title.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "-").replace(/\s+/g, " ").trim().slice(0, 80).trim();
  return `${cleaned === "" ? "chat" : cleaned}.${ext}`;
}

/** Source names as an export lists them: "name" or "name (p. 3)". */
export function sourceLabels(items: readonly SourceItem[]): string[] {
  return items.map((i) => {
    const pages = formatPages(i.pages);
    return pages === null ? i.name : `${i.name} (${pages})`;
  });
}

/** The shown path of a saved chat as export rows (no thinking, no steps). */
export function savedToExportMessages(messages: readonly ConversationMessage[]): ExportMessage[] {
  return messages.map((m) => ({
    role: m.role,
    content: m.content,
    model: m.model,
    status: m.status,
    cutOff: m.cut_off === true,
    sources: sourceLabels(sourceItems(m.source_refs ?? [])),
    attachments: (m.attachments ?? []).map((a) => a.filename),
  }));
}

export const EXPORT_FAILED_COPY = "Could not export this chat.";

/**
 * Build the file and hand it to the browser. Throws when the download fails (the caller shows
 * `EXPORT_FAILED_COPY`); only the error's class name is logged, never its message.
 */
export function exportChatFile(
  input: { title: string; messages: ExportMessage[]; catalog: readonly ModelDescriptor[] },
  ext: "md" | "txt",
): void {
  try {
    const doc: ChatExportInput = {
      title: input.title,
      exportedAt: new Date(),
      messages: input.messages,
      modelLabel: (id) => modelLabel(id, input.catalog),
    };
    const text = ext === "md" ? chatToMarkdown(doc) : chatToText(doc);
    const type = ext === "md" ? "text/markdown;charset=utf-8" : "text/plain;charset=utf-8";
    downloadBlob(new Blob([text], { type }), exportFileName(input.title, ext));
  } catch (err) {
    console.warn("chat export failed", err instanceof Error ? err.name : "error");
    throw err;
  }
}
