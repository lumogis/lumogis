// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the chat export builders (LUM-1014): exact output, and what is never in it.

import { describe, expect, it, vi } from "vitest";

import type { ConversationMessage } from "../../../src/api/conversations";
import {
  chatToMarkdown,
  chatToText,
  exportFileName,
  savedToExportMessages,
  type ChatExportInput,
  type ExportMessage,
} from "../../../src/features/chat/exportChat";

const AT = new Date(2026, 10, 25, 9, 5);
const label = (id: string | null | undefined): string | null => (id === "llama" ? "Local · Llama" : null);

function input(messages: ExportMessage[]): ChatExportInput {
  return { title: "Roof quote", exportedAt: AT, messages, modelLabel: label };
}

const TURN: ExportMessage[] = [
  { role: "user", content: "What did the roofer quote?", status: "complete", cutOff: false, sources: [], attachments: ["quote.pdf"] },
  { role: "assistant", content: "**2400** euros.", model: "llama", status: "complete", cutOff: false, sources: ["a.pdf (p. 3)", "b.md"], attachments: [] },
];

describe("exportChat", () => {
  it("writes the Markdown golden string", () => {
    expect(chatToMarkdown(input(TURN))).toBe(
      [
        "# Roof quote",
        "",
        "_Exported from Lumogis on 2026-11-25 09:05 (local time)_",
        "",
        "## You",
        "What did the roofer quote?",
        "",
        "Attached: quote.pdf",
        "",
        "## Lumogis · Local · Llama",
        "**2400** euros.",
        "",
        "Sources: a.pdf (p. 3), b.md",
        "",
      ].join("\n"),
    );
  });

  it("writes the plain-text golden string", () => {
    expect(chatToText(input(TURN))).toBe(
      [
        "Roof quote",
        "",
        "Exported from Lumogis on 2026-11-25 09:05 (local time)",
        "",
        "You:",
        "What did the roofer quote?",
        "",
        "Attached: quote.pdf",
        "",
        "Lumogis (Local · Llama):",
        "**2400** euros.",
        "",
        "Sources: a.pdf (p. 3), b.md",
        "",
      ].join("\n"),
    );
  });

  it("names the model 'Lumogis' alone when none is known, and marks stopped, cut off and empty answers", () => {
    const md = chatToMarkdown(
      input([
        { role: "assistant", content: "part", status: "stopped", cutOff: false, sources: [], attachments: [] },
        { role: "assistant", content: "long", status: "complete", cutOff: true, sources: [], attachments: [] },
        { role: "assistant", content: "", status: "error", cutOff: false, sources: [], attachments: [] },
      ]),
    );
    expect(md).toContain("## Lumogis · Lumogis\npart _(stopped)_");
    expect(md).toContain("long _(cut off)_");
    expect(md).toContain("_(no answer)_");
  });

  it("exports a system row as Context", () => {
    const md = chatToMarkdown(input([{ role: "system", content: "[Prior context]", status: "complete", cutOff: false, sources: [], attachments: [] }]));
    expect(md).toContain("## Context\n[Prior context]");
  });

  it("never carries thinking, steps, snippets or ids, even when the saved rows have them", () => {
    const saved: ConversationMessage[] = [
      {
        message_id: "m1",
        seq: 1,
        role: "assistant",
        content: "answer",
        status: "complete",
        created_at: "2026-11-25T08:00:00Z",
        model: "llama",
        thinking: "SECRET-THINKING",
        steps: [{ kind: "tool", label: "SECRET-STEP", write: false, ran: true }],
        source_refs: [
          { file_path: "/lib/0123456789abcdef0123456789abcdef_report.pdf", document_id: 77, snippet: "SECRET-SNIPPET", page_start: 3 },
        ],
      },
    ];
    const out = chatToMarkdown(input(savedToExportMessages(saved))) + chatToText(input(savedToExportMessages(saved)));
    expect(out).toContain("Sources: report.pdf (p. 3)");
    for (const secret of ["SECRET-THINKING", "SECRET-STEP", "SECRET-SNIPPET", "/lib/", "77", "0123456789abcdef"]) {
      expect(out).not.toContain(secret);
    }
  });

  it("makes safe file names", () => {
    expect(exportFileName("Roof: quote/2026?", "md")).toBe("Roof- quote-2026-.md");
    expect(exportFileName("   ", "txt")).toBe("chat.txt");
    expect(exportFileName("x".repeat(200), "md")).toBe(`${"x".repeat(80)}.md`);
    expect(exportFileName("a\u0000b", "txt")).toBe("a-b.txt");
  });
});

describe("exportChatFile (LUM-1047)", () => {
  it("throws on a failed download", async () => {
    const { exportChatFile } = await import("../../../src/features/chat/exportChat");
    const spy = vi.spyOn(console, "warn").mockImplementation(() => {});
    const create = vi.spyOn(URL, "createObjectURL").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => exportChatFile({ title: "T", messages: [], catalog: [] }, "md")).toThrow();
    expect(spy).toHaveBeenCalledWith("chat export failed", "Error");
    create.mockRestore();
    spy.mockRestore();
  });
});
