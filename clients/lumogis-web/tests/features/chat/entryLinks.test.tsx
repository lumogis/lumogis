// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1037 — placing the names Core sent as links in an answer. The planner is pure; the
// shared cases in `entry-link-cases.json` are also checked by Core's own matcher test (U20).

import { render, screen } from "@testing-library/react";
import { marked } from "marked";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { AnswerText } from "../../../src/features/chat/AnswerText";
import { linkableText, planEntryLinks, splitLeafWithLinks, type EntryRef } from "../../../src/features/chat/entryLinks";
import { sourceItems } from "../../../src/features/chat/sourceNames";
import cases from "../../fixtures/entry-link-cases.json";

const lex = (md: string) => marked.lexer(md, { gfm: true, breaks: true });
const ref = (entity_id: string, text: string): EntryRef => ({ entity_id, text });

function renderAnswer(text: string, refs: EntryRef[]) {
  return render(
    <MemoryRouter>
      <AnswerText text={text} entryRefs={refs} />
    </MemoryRouter>,
  );
}

function flatten(plan: ReturnType<typeof planEntryLinks>) {
  return [...plan.entries()]
    .flatMap(([block, links]) =>
      links.map((l) => ({ entity_id: l.ref.entity_id, text: l.ref.text, block, leaf: l.leaf, start: l.start })),
    )
    .sort((a, b) => a.block - b.block || a.leaf - b.leaf || a.start - b.start);
}

describe("entry links", () => {
  it("W10: links the first mention inside the strong, once, to the entry page", () => {
    renderAnswer("Ask **Dr. Meier** and Dr. Meier", [ref("e1", "Dr. Meier")]);
    const links = screen.getAllByTestId("answer-entry-link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "/entities/e1");
    expect(links[0]!.closest("strong")).not.toBeNull();
  });

  it("W11: never links inside code, an existing link or a heading; the paragraph mention links", () => {
    const whole = renderAnswer("`Meier` [Meier](https://x.example)\n\n# Meier\n\nMeier called.", [ref("e1", "Meier")]);
    const links = screen.getAllByTestId("answer-entry-link");
    expect(links).toHaveLength(1);
    expect(links[0]!.closest("p")).toHaveTextContent("Meier called.");
    whole.unmount();
    for (const block of ["`Meier`", "[Meier](https://x.example)", "# Meier"]) {
      const { unmount } = renderAnswer(`${block}\n\nMeier here.`, [ref("e1", "Meier")]);
      const found = screen.getAllByTestId("answer-entry-link");
      expect(found).toHaveLength(1);
      expect(found[0]!.closest("p")).toHaveTextContent("Meier here.");
      unmount();
    }
  });

  it("W15: linkableText skips headings, code and header cells; a name split by markup never matches", () => {
    expect(linkableText(lex("# Meier")[0]!)).toBe("");
    expect(linkableText(lex("`Meier` and [Meier](https://x)")[0]!)).toBe(" and ");
    const table = lex("| Meier | Notes |\n| --- | --- |\n| Meier | ok |")[0]!;
    expect(linkableText(table)).toBe(["Meier", "ok"].join("\u0000"));
    expect(flatten(planEntryLinks(lex("| Meier | Notes |\n| --- | --- |\n| Meier | ok |"), [ref("e1", "Meier")]))).toEqual([
      { entity_id: "e1", text: "Meier", block: 0, leaf: 0, start: 0 },
    ]);
    expect(planEntryLinks(lex("Dr. **Meier** said"), [ref("e1", "Dr. Meier")]).size).toBe(0);
    expect(planEntryLinks(lex("nothing here"), [ref("e1", "Meier")]).size).toBe(0);
    // A skipped span is never shifted.
    expect(splitLeafWithLinks("abc Meier", [{ ref: ref("e1", "Meier"), leaf: 0, start: 0 }])).toEqual(["abc Meier"]);
  });

  it("W15b: sourceItems keeps whose only for exactly the two known values", () => {
    const items = sourceItems([
      { file_path: "/a.pdf", document_id: 1, whose: "mine" },
      { file_path: "/b.pdf", document_id: 2, whose: "yours" },
      { file_path: "/c.pdf", document_id: null, whose: "household" },
    ]);
    expect(items.map((i) => i.whose)).toEqual([null, "yours", null]);
  });

  for (const c of cases) {
    it(`W16: shared case — ${c.name}`, () => {
      expect(flatten(planEntryLinks(lex(c.markdown), c.refs))).toEqual(
        [...c.linked].sort((a, b) => a.block - b.block || a.leaf - b.leaf || a.start - b.start),
      );
    });
  }

  it("W17: marked keeps raw characters in a text leaf, so names with & and quotes link", () => {
    const [p] = lex('AT&T said "Dr. Meier"');
    expect(linkableText(p!)).toBe('AT&T said "Dr. Meier"');
    renderAnswer('AT&T said "Dr. Meier"', [ref("e1", "AT&T"), ref("e2", "Dr. Meier")]);
    expect(screen.getAllByTestId("answer-entry-link").map((a) => a.textContent)).toEqual(["AT&T", "Dr. Meier"]);
  });

  it("W18: prefix names claim spans, accented names link, possessives link", () => {
    renderAnswer("Anna Schmidt came. Later Anna left.", [ref("id2", "Anna"), ref("id1", "Anna Schmidt")]);
    const links = screen.getAllByTestId("answer-entry-link");
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["Anna Schmidt", "/entities/id1"],
      ["Anna", "/entities/id2"],
    ]);
    expect(links[1]!.previousSibling!.textContent).toBe(" came. Later ");
  });

  it("W18b: Özdemir, Zoë, Émile and Müller's link; Meier inside Dr. Meier does not take the span", () => {
    renderAnswer("Özdemir met Zoë and Émile. Müller's note.", [
      ref("a", "Özdemir"),
      ref("b", "Zoë"),
      ref("c", "Émile"),
      ref("d", "Müller"),
    ]);
    expect(screen.getAllByTestId("answer-entry-link").map((a) => a.textContent)).toEqual([
      "Özdemir",
      "Zoë",
      "Émile",
      "Müller",
    ]);
    const plan = planEntryLinks(lex("Dr. Meier said Meier's plan"), [ref("m", "Meier"), ref("dm", "Dr. Meier")]);
    expect(flatten(plan).map((l) => [l.text, l.start])).toEqual([
      ["Dr. Meier", 0],
      ["Meier", 15],
    ]);
  });

  it("links nothing when Core sent nothing (and never a name it did not send)", () => {
    renderAnswer("Dr. Meier called.", []);
    expect(screen.queryByTestId("answer-entry-link")).toBeNull();
  });
});
