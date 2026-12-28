// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-968 — "These are two different…" dialog. Grouping, ownership and what moves are
// decided and proven on the server (pytest, live Postgres); this file proves the
// request shape, when Next and Split can be pressed, the copy that tells the member what
// will happen first, and how the server's refusals are shown.

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import type {
  EntityCard,
  EntityMovableMention,
  EntitySplitSuggestions,
} from "../../../src/api/search";
import { EntitySplitDialog } from "../../../src/features/entities/EntitySplitDialog";
import { jsonResponse } from "../../helpers/jsonResponse";

const THIS: EntityCard = {
  entity_id: "e1",
  name: "Peter",
  type: "PERSON",
  aliases: ["Pete", "Petey"],
  summary: null,
  sources: [],
  scope: "personal",
  owner_user_id: null,
  share_status: "personal",
  is_owner: true,
  version: 4,
};

const mention = (id: number, title: string): EntityMovableMention => ({
  kind: "document",
  ref_id: String(id),
  title,
  mentioned_at: "2026-12-01T10:00:00Z",
  relation_id: id,
});

const SUGGESTIONS: EntitySplitSuggestions = {
  groups: [
    {
      items: [mention(11, "Acme invoice"), mention(12, "Acme contract")],
      co_mentioned: ["Acme", "Maria"],
      first_at: "2026-11-01T10:00:00Z",
      last_at: "2026-12-01T10:00:00Z",
    },
    {
      items: [mention(21, "Garden notes"), mention(22, "Fence quote")],
      co_mentioned: ["Garden"],
      first_at: "2026-10-01T10:00:00Z",
      last_at: "2026-10-05T10:00:00Z",
    },
  ],
  ungrouped: [mention(31, "Loose chat")],
  total: 5,
  truncated: false,
};

const OK = {
  original: { ...THIS, version: 5 },
  new: { ...THIS, entity_id: "e9", name: "Peter K", version: 1 },
  moved: 2,
  shared_copy: false,
  search_ready: true,
};

type Handler = (url: string, init?: RequestInit) => Response;

function setup(
  postHandler: Handler = () => jsonResponse(200, OK),
  suggestions: EntitySplitSuggestions = SUGGESTIONS,
) {
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (String(url).includes("/split-suggestions")) return jsonResponse(200, suggestions);
    return postHandler(String(url), init);
  });
  const client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  const onSplit = vi.fn();
  const onClose = vi.fn();
  const onReload = vi.fn();
  render(
    <MemoryRouter>
      <div id="root" />
      <EntitySplitDialog
        entry={THIS}
        client={client}
        onClose={onClose}
        onSplit={onSplit}
        onReload={onReload}
      />
    </MemoryRouter>,
  );
  const posts = () => fetchImpl.mock.calls.filter(([u]) => String(u).endsWith("/split"));
  return { fetchImpl, onSplit, onClose, onReload, posts };
}

const next = () => screen.getByRole("button", { name: "Next" });

async function loaded() {
  await screen.findByRole("checkbox", { name: "Acme invoice" });
}

async function pickAcmeAndContinue() {
  await loaded();
  await userEvent.click(screen.getByRole("checkbox", { name: "Acme invoice" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Acme contract" }));
  await userEvent.click(next());
}

describe("EntitySplitDialog", () => {
  it("S1 starts with nothing ticked and Next disabled; a group switch ticks and unticks its items", async () => {
    setup();
    await loaded();
    expect(next()).toBeDisabled();
    for (const cb of screen.getAllByRole("checkbox")) expect(cb).not.toBeChecked();
    const switches = screen.getAllByRole("switch", { name: /Belongs to the new entry/ });
    expect(switches).toHaveLength(2);
    expect(screen.getByText("With Acme, Maria")).toBeInTheDocument();
    await userEvent.click(switches[0]);
    expect(screen.getByRole("checkbox", { name: "Acme invoice" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Acme contract" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Garden notes" })).not.toBeChecked();
    expect(next()).toBeEnabled();
    await userEvent.click(switches[0]);
    expect(screen.getByRole("checkbox", { name: "Acme invoice" })).not.toBeChecked();
    expect(next()).toBeDisabled();
  });

  it("S2 ticking every listed item disables Next and says to use Edit names instead", async () => {
    setup();
    await loaded();
    for (const sw of screen.getAllByRole("switch", { name: /Belongs to the new entry/ })) {
      await userEvent.click(sw);
    }
    await userEvent.click(screen.getByRole("checkbox", { name: "Loose chat" }));
    expect(next()).toBeDisabled();
    expect(screen.getByTestId("split-takes-all")).toHaveTextContent(
      "To give all of these a new name, use Edit names instead.",
    );
    await userEvent.click(screen.getByRole("checkbox", { name: "Loose chat" }));
    expect(next()).toBeEnabled();
  });

  it("S3 when the list is cut off, ticking all of it is allowed and the line says the others stay", async () => {
    setup(undefined, { ...SUGGESTIONS, total: 450, truncated: true });
    await loaded();
    expect(screen.getByTestId("split-truncated")).toHaveTextContent(
      "Showing the newest 5 of 450. The others stay with this entry.",
    );
    for (const sw of screen.getAllByRole("switch", { name: /Belongs to the new entry/ })) {
      await userEvent.click(sw);
    }
    await userEvent.click(screen.getByRole("checkbox", { name: "Loose chat" }));
    expect(next()).toBeEnabled();
  });

  it("S4 step 2 shows the inherited names read-only, refuses this entry's name, and says what happens", async () => {
    setup();
    await pickAcmeAndContinue();
    expect(screen.getByTestId("split-inherited")).toHaveTextContent("Peter, Pete, Petey");
    expect(screen.getByTestId("split-summary")).toHaveTextContent("2 mentions move to the new entry");
    expect(screen.getByTestId("split-summary")).toHaveTextContent(
      "New mentions of “Peter” will still go to “Peter”",
    );
    expect(screen.getByText(/stays private unless a document you move is shared/)).toBeInTheDocument();
    const split = screen.getByRole("button", { name: "Split" });
    expect(split).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Name of the new entry"), "  peter ");
    expect(screen.getByTestId("split-same-name")).toBeInTheDocument();
    expect(split).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Name of the new entry"));
    await userEvent.type(screen.getByLabelText("Name of the new entry"), "Peter K");
    expect(screen.queryByTestId("split-same-name")).not.toBeInTheDocument();
    expect(split).toBeEnabled();
  });

  it("S5 sends exactly the chosen ids, the added names only, and the removed names", async () => {
    const { posts, onSplit } = setup();
    await pickAcmeAndContinue();
    await userEvent.type(screen.getByLabelText("Name of the new entry"), "Peter K");
    await userEvent.type(screen.getByLabelText("Add another name"), "Pete K{Enter}");
    expect(screen.queryByTestId("split-removal-note")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /Remove “Petey” from “Peter”/ }));
    expect(screen.getByTestId("split-removal-note")).toHaveTextContent(
      "will move to the new entry the next time Lumogis reads them",
    );
    await userEvent.click(screen.getByRole("button", { name: "Split" }));
    await waitFor(() => expect(onSplit).toHaveBeenCalledWith(OK));
    expect(posts()).toHaveLength(1);
    const [url, init] = posts()[0];
    expect(String(url)).toContain("/api/v1/kg/entities/e1/split");
    expect(JSON.parse(String(init?.body))).toEqual({
      version: 4,
      name: "Peter K",
      relation_ids: [11, 12],
      other_names: ["Pete K"],
      remove_from_original: ["Petey"],
    });
  });

  async function failWith(status: number, body: unknown) {
    const ctx = setup(() => jsonResponse(status, body));
    await pickAcmeAndContinue();
    await userEvent.type(screen.getByLabelText("Name of the new entry"), "Peter K");
    await userEvent.click(screen.getByRole("button", { name: "Split" }));
    return ctx;
  }

  it("S6 name_in_use names the other entry with a link", async () => {
    await failWith(409, {
      detail: {
        error: "name_in_use",
        code: "name_in_use",
        conflicting_entity_id: "e7",
        conflicting_name: "Peter K",
        name: "Peter K",
        conflicting_is_staged: false,
      },
    });
    expect(await screen.findByText(/You already have an entry called “Peter K”/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open it" })).toHaveAttribute("href", "/entities/e7");
  });

  it("S7 version_conflict offers Reload and sends no second POST by itself", async () => {
    const { onReload, posts } = await failWith(409, {
      detail: { error: "version_conflict", code: "version_conflict", current_version: 9 },
    });
    expect(await screen.findByText(/This entry changed since you opened this/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(onReload).toHaveBeenCalledTimes(1);
    expect(posts()).toHaveLength(1);
  });

  it("S8 relation_not_found reads the same way and reloads", async () => {
    const { onReload } = await failWith(422, {
      detail: { error: "relation_not_found", code: "relation_not_found" },
    });
    expect(await screen.findByText(/This entry changed since you opened this/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(onReload).toHaveBeenCalled();
  });

  it("S9 staged_entry, split_takes_all and an unknown error each have their own text", async () => {
    await failWith(422, { detail: { error: "staged_entry", code: "staged_entry" } });
    expect(
      await screen.findByText("Lumogis is still checking this entry. Try again later."),
    ).toBeInTheDocument();
  });

  it("S10 split_takes_all points at Edit names", async () => {
    await failWith(422, { detail: { error: "split_takes_all", code: "split_takes_all" } });
    expect(
      await screen.findByText("To give all of these a new name, use Edit names instead."),
    ).toBeInTheDocument();
  });

  it("S11 a store error gives the generic retry text", async () => {
    await failWith(503, { detail: { error: "store_unavailable", code: "store_unavailable" } });
    expect(await screen.findByText("Couldn't split this entry. Try again.")).toBeInTheDocument();
  });

  it("S12 Back returns to the list with the ticks kept", async () => {
    setup();
    await pickAcmeAndContinue();
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByRole("checkbox", { name: "Acme invoice" })).toBeChecked();
  });
});
