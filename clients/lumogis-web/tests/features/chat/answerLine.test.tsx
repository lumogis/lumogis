// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1037 — the line under an answer: its words, its folded sources, and the counts. Which
// files are "yours" or "household" is decided by Core per reader (Core tests B1, B10, B11);
// these tests only check what the page shows for the labels Core sent.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { ChatRoute } from "../../../src/api/chat";
import type { ModelDescriptor } from "../../../src/api/models";
import { AnswerLine } from "../../../src/features/chat/AnswerLine";
import { answerLineText } from "../../../src/features/chat/answerMeta";
import { SourcePills } from "../../../src/features/chat/SourcePills";
import { sourceCounts, sourceItems, type SourceItem } from "../../../src/features/chat/sourceNames";

const LLAMA = { id: "llama", label: "Llama 3.2", is_local: true, enabled: true, provider: "ollama", accepts_images: true } as ModelDescriptor;
const CLAUDE = { id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic", accepts_images: true } as ModelDescriptor;
const CATALOG = [LLAMA, CLAUDE];
const LOCAL: ChatRoute = { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false };
const CLOUD: ChatRoute = { path: "cloud", auto: false, model: "claude", reasons: [], kept_local_sent: false };
const none = { yours: 0, household: 0, other: 0, web: 0 };

const item = (name: string, documentId: number | null, whose: SourceItem["whose"]): SourceItem => ({
  name,
  documentId,
  snippet: null,
  pages: [],
  whose,
});

describe("answerLineText", () => {
  it("W1: local, mixed counts", () => {
    expect(answerLineText(LOCAL, "llama", CATALOG, { yours: 1, household: 2, other: 0, web: 0 })?.text).toBe(
      "At home · used 2 household items and 1 of yours",
    );
  });

  it("W2: only yours, only household, singulars", () => {
    expect(answerLineText(LOCAL, null, CATALOG, { yours: 3, household: 0, other: 0, web: 0 })?.text).toBe("At home · used 3 of yours");
    expect(answerLineText(LOCAL, null, CATALOG, { yours: 0, household: 1, other: 0, web: 0 })?.text).toBe("At home · used 1 household item");
    expect(answerLineText(LOCAL, null, CATALOG, { yours: 1, household: 0, other: 0, web: 0 })?.text).toBe("At home · used 1 of yours");
  });

  it("W3: online uses the catalog label; an unlisted model id is never shown", () => {
    expect(answerLineText(CLOUD, "claude", CATALOG, none)?.text).toBe("Claude, online");
    const unlisted = answerLineText({ ...CLOUD, model: "gpt-x-2026" }, "gpt-x-2026", CATALOG, { yours: 1, household: 0, other: 0, web: 0 });
    expect(unlisted?.text).toBe("Online · used 1 of yours");
    expect(unlisted?.text).not.toContain("gpt-x-2026");
  });

  it("W4: no route falls back to the model; nothing known says nothing", () => {
    expect(answerLineText(null, "llama", CATALOG, none)?.text).toBe("At home");
    expect(answerLineText(null, "claude", CATALOG, none)?.text).toBe("Claude, online");
    expect(answerLineText(null, "nope", CATALOG, none)).toBeNull();
    expect(answerLineText(null, null, CATALOG, { yours: 3, household: 0, other: 0, web: 0 })?.text).toBe("Used 3 of yours");
  });

  it("W5: files that could not be labelled are looked at, not counted as whose", () => {
    expect(answerLineText(LOCAL, null, CATALOG, { yours: 0, household: 0, other: 2, web: 0 })?.text).toBe("At home · looked at 2 files");
    expect(answerLineText(LOCAL, null, CATALOG, { yours: 0, household: 0, other: 1, web: 0 })?.text).toBe("At home · looked at 1 file");
  });

  it("W6: a warning route carries the words in the accessible name and the amber mark", () => {
    const sent: ChatRoute = { ...CLOUD, kept_local_sent: true };
    expect(answerLineText(sent, "claude", CATALOG, none)?.label).toBe(
      "Claude, online, with something Auto keeps on this computer",
    );
    render(
      <MemoryRouter>
        <AnswerLine route={sent} model="claude" catalog={CATALOG} sources={[]} />
      </MemoryRouter>,
    );
    const line = screen.getByTestId("answer-line");
    expect(line).toHaveAttribute("data-warning", "true");
    expect(line).toHaveAttribute("aria-label", "Claude, online, with something Auto keeps on this computer");
    expect(line.querySelector("svg.text-amber-600")).not.toBeNull();
  });

  it("a future path has no where part, but the counts still show", () => {
    const later = { ...LOCAL, path: "later" } as unknown as ChatRoute;
    expect(answerLineText(later, null, CATALOG, { yours: 1, household: 0, other: 0, web: 0 })?.text).toBe("Used 1 of yours");
  });

  it("an approved text says how many items were hidden (LUM-1127)", () => {
    const none = { yours: 0, household: 0, other: 0, web: 0 };
    const line = (hidden_items?: number) =>
      answerLineText({ ...LOCAL, path: "cleaned", model: "claude", hidden_items }, null, CATALOG, none)?.text;
    expect([line(4), line(1), line(0), line()]).toEqual([
      "Online, 4 items hidden",
      "Online, 1 item hidden",
      "Online, nothing hidden",
      "Online, nothing hidden",
    ]);
  });
});

describe("sourceCounts", () => {
  it("W8: counts documents once each, after the dedupe", () => {
    const items = sourceItems([
      { file_path: "/a.pdf", document_id: 1, whose: "yours", page_start: 1 },
      { file_path: "/a.pdf", document_id: 1, whose: "yours", page_start: 2 },
      { file_path: "/a.pdf", document_id: 1, whose: "yours", page_start: 3 },
      { file_path: "/h.pdf", document_id: 2, whose: "household" },
    ]);
    expect(sourceCounts(items)).toEqual({ yours: 1, household: 1, other: 0, web: 0 });
  });

  it("W8b: an attachment read whole has no citation and is not counted", () => {
    const items = sourceItems([{ file_path: "/h.pdf", document_id: 2, whose: "household" }]);
    expect(answerLineText(LOCAL, null, CATALOG, sourceCounts(items))?.text).toBe("At home · used 1 household item");
  });
});

describe("AnswerLine", () => {
  const sources = [item("mine.pdf", 1, "yours"), item("house.pdf", 2, "household"), item("gone.pdf", null, null)];
  const renderLine = (s: SourceItem[]) =>
    render(
      <MemoryRouter>
        <AnswerLine route={LOCAL} model="llama" catalog={CATALOG} sources={s} />
      </MemoryRouter>,
    );

  it("W7: folded by default; a tap shows Yours, Household and the rest", async () => {
    renderLine(sources);
    const button = screen.getByRole("button", { name: /At home · used 1 household item and 1 of yours/ });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByTestId("answer-line-sources")).not.toBeVisible();
    await userEvent.setup().click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("chat-sources-yours")).toHaveTextContent("Yours");
    expect(screen.getByTestId("chat-sources-yours")).toHaveTextContent("mine.pdf");
    expect(screen.getByTestId("chat-sources-household")).toHaveTextContent("house.pdf");
    expect(screen.getByTestId("chat-sources")).toHaveTextContent("gone.pdf");
    expect(screen.getByText("No longer in your Library")).toBeInTheDocument();
  });

  it("W7b: no sources, no button and no disclosure", () => {
    renderLine([]);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByTestId("answer-line-sources")).toBeNull();
    expect(screen.getByTestId("answer-line")).toHaveTextContent("At home");
  });
});

describe("SourcePills grouped", () => {
  it("W9: unlabelled files go under Looked at:, empty groups are not drawn", () => {
    render(
      <MemoryRouter>
        <SourcePills items={[item("a.pdf", 1, null)]} grouped />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("chat-sources-yours")).toBeNull();
    expect(screen.queryByTestId("chat-sources-household")).toBeNull();
    expect(screen.getByTestId("chat-sources")).toHaveTextContent("Looked at:");
  });
});
