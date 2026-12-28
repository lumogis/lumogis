// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1146 — the Email page's category and label buttons.
import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { EmailSignalRow } from "../../../src/api/emailSources";
import type { CategoryItem } from "../../../src/api/meEmailLabels";
import { CategoryFilter } from "../../../src/features/email/CategoryFilter";
import { inPick, NO_PICK, type CategoryPick } from "../../../src/features/email/categoryPick";

function cat(slug: string, label: string, parent = "", enabled = true): CategoryItem {
  return { slug, label, parent, enabled, is_custom: false, is_protected: false, sort: 0, hint: "" };
}

const TAXONOMY = [
  cat("family_personal", "People"),
  cat("admin", "Admin"),
  cat("updates", "Updates"),
  cat("promotional_bulk", "Offers"),
  cat("school", "School", "admin"),
  cat("bills_finance", "Bills & finance", "admin"),
];

function mail(
  signal_id: string,
  top_category: string,
  labels: string[] = [],
  extra: Partial<EmailSignalRow> = {},
): EmailSignalRow {
  return {
    signal_id,
    source_id: "src",
    title: signal_id,
    url: signal_id,
    category: labels[0] ?? top_category,
    category_label: "",
    scope: "personal",
    published_at: null,
    content_summary: "",
    top_category,
    labels: labels.map((slug) => ({
      slug,
      label: TAXONOMY.find((c) => c.slug === slug)?.label ?? slug,
    })),
    ...extra,
  };
}

const MAIL = [
  mail("fees", "admin", ["school", "bills_finance"]),
  mail("trip", "admin", ["school"]),
  mail("paid", "admin", ["bills_finance"], { triage_status: "done" }),
  mail("hello", "family_personal"),
  // Shared mail of a member who has a category of their own.
  mail("boat", "boats"),
];

function Page() {
  const [pick, setPick] = useState<CategoryPick>(NO_PICK);
  return (
    <>
      <CategoryFilter signals={MAIL} taxonomy={TAXONOMY} pick={pick} onPick={setPick} />
      <ul aria-label="mail">
        {MAIL.filter((s) => inPick(s, pick)).map((s) => (
          <li key={s.signal_id}>{s.title}</li>
        ))}
      </ul>
    </>
  );
}

const shown = () =>
  within(screen.getByRole("list", { name: "mail" }))
    .queryAllByRole("listitem")
    .map((li) => li.textContent);
const names = (group: string) =>
  within(screen.getByRole("group", { name: group }))
    .getAllByRole("button")
    .map((b) => b.textContent);

describe("CategoryFilter", () => {
  it("shows the categories with the mail still open, and labels inside the picked one", async () => {
    render(<Page />);
    // Done mail is not counted.
    expect(names("Category filters")).toEqual(["All", "People 1", "Admin 2", "Updates 0", "Offers 0"]);
    expect(screen.queryByRole("group", { name: /Labels in/ })).toBeNull();
    // Another member's category shows under All only.
    expect(shown()).toContain("boat");

    await userEvent.click(screen.getByRole("button", { name: "Admin 2" }));
    expect(shown()).toEqual(["fees", "trip", "paid"]);
    expect(names("Labels in Admin")).toEqual(["All", "School", "Bills & finance"]);

    // "fees" has Bills as an extra label.
    await userEvent.click(screen.getByRole("button", { name: "Bills & finance" }));
    expect(shown()).toEqual(["fees", "paid"]);

    await userEvent.click(screen.getByRole("button", { name: "People 1" }));
    expect(shown()).toEqual(["hello"]);
    expect(screen.queryByRole("group", { name: /Labels in/ })).toBeNull();
  });
});
