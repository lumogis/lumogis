// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1145 — suggested labels: show, accept with changes, turn down.
import { beforeEach, describe, expect, it } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { LabelSuggestions } from "../../../src/features/me/LabelSuggestions";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { ITEMS, mail, ownWordsApi } from "./ownWordsFake";

beforeEach(() => {
  seedSignedInDevice("u1");
});

const HEALTH = {
  key: "health", label: "Health", parent: "admin", about: "doctors and pharmacies",
  match: null, mails: 12, senders: ["Dr Weber", "Dental Care"], from_label: null,
};

function open(fetchImpl: typeof fetch) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <LabelSuggestions items={ITEMS} />
    </AuthProvider>,
  );
}

describe("LabelSuggestions", () => {
  it("accepts a suggestion with changes, and offers its mail by key", async () => {
    const api = ownWordsApi({ suggestions: [HEALTH], older: [mail("m1", "Your appointment")] });
    open(api.fetchImpl);
    expect(
      await screen.findByText("Health. 12 mails, for example from Dr Weber and Dental Care."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show them: Health" }));
    expect(await screen.findByText("Your appointment")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Add label: Health" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Doctors" } });
    expect(api.sent("own-words/save")).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved 1 label.")).toBeInTheDocument();
    // Saved under another name: without being turned down it would come back.
    expect(api.sent("turn-down")).toEqual([{ key: "health" }]);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Add label: Health" })).toBeNull());
    expect(api.sent("own-words/save")).toEqual([
      {
        categories: [{ slug: "doctors", label: "Doctors", parent: "admin", hint: "doctors and pharmacies" }],
        rules: [],
      },
    ]);
    await waitFor(() =>
      expect(api.sent("own-words/older")).toContainEqual({ slug: "doctors", key: "health" }),
    );
    expect(await screen.findByRole("button", { name: "Show them" })).toBeInTheDocument();
  });

  it("makes a company's rule, and moves mail of another label only with Move them too", async () => {
    const api = ownWordsApi({
      suggestions: [
        { ...HEALTH, key: "from:shop.example", label: "Shop", match: { sender_domain: ["shop.example"] }, from_label: "school" },
      ],
      older: [mail("m1", "Order")],
    });
    open(api.fetchImpl);
    await userEvent.click(await screen.findByRole("button", { name: "Add label: Shop" }));
    expect(screen.getByText("from everyone at shop.example → Shop")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await userEvent.click(await screen.findByRole("button", { name: "Move them too" }));
    expect(screen.getByRole("button", { name: "Move 1 mail" })).toBeInTheDocument();
    expect(api.sent("email/moves")).toEqual([]);
  });

  it("counts as saved although turning the suggestion down fails", async () => {
    const api = ownWordsApi({ suggestions: [HEALTH], turnDown: [429, "rate_limited"] });
    open(api.fetchImpl);
    await userEvent.click(await screen.findByRole("button", { name: "Add label: Health" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved 1 label.")).toBeInTheDocument();
    expect(api.sent("turn-down")).toEqual([{ key: "health" }]);
  });

  it("turns one down and then shows nothing", async () => {
    const api = ownWordsApi({ suggestions: [HEALTH] });
    open(api.fetchImpl);
    await userEvent.click(await screen.findByRole("button", { name: "No, thanks: Health" }));
    await waitFor(() => expect(screen.queryByText("Suggested labels")).toBeNull());
    expect(api.sent("turn-down")).toEqual([{ key: "health" }]);
    expect(api.sent("own-words/save")).toEqual([]);
  });
});
