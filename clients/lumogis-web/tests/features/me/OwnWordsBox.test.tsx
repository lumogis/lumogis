// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1145 — own words: read, check, change, save; rule by hand; older mail.
import { beforeEach, describe, expect, it } from "vitest";
import { useQuery } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { MeEmailLabelsView } from "../../../src/features/me/MeEmailLabelsView";
import { OwnWordsList } from "../../../src/features/me/OwnWordsList";
import { addPlaces } from "../../../src/features/me/sentences";
import { seedSignedInDevice } from "../../helpers/signedInDevice";
import { ITEMS, mail, ownWordsApi, place } from "./ownWordsFake";

beforeEach(() => {
  seedSignedInDevice("u1");
});

/** The API, with the answers to ``path`` held back until ``release``. */
function holding(fetchImpl: typeof fetch, path: string, when = "") {
  let release = () => {};
  const held = new Promise<void>((r) => (release = r));
  const wrapped = (async (input: RequestInfo, init?: RequestInit) => {
    if (String(input).endsWith(path) && String(init?.body).includes(when)) await held;
    return fetchImpl(input, init);
  }) as typeof fetch;
  return { fetchImpl: wrapped, release: () => release() };
}

async function open(fetchImpl: typeof fetch, beside?: ReactNode) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <MeEmailLabelsView />
      {beside}
    </AuthProvider>,
  );
  return screen.findByLabelText("What should go where?");
}

async function readText(fetchImpl: typeof fetch, text: string) {
  fireEvent.change(await open(fetchImpl), { target: { value: text } });
  await userEvent.click(screen.getByRole("button", { name: "Read it" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
}

const card = (name: string) =>
  within(screen.getByRole("list", { name: "To check" })).getByRole("listitem", { name });

const pick = (value: string, name: string, mails = 3, kind = "sender") => ({
  kind, value, name, mails,
});

describe("own words", () => {
  it("fills the list, names what it didn't understand, and saves nothing before Save", async () => {
    const api = ownWordsApi({
      read: (text) =>
        text.startsWith("School")
          ? { places: [place("School", { slug: "school", values: [pick("office@school.example", "")] })] }
          : text.startsWith("Garden")
            ? { places: [place("Garden", { about: "plants and seeds" })] }
            : { note: "exception" },
    });
    await readText(api.fetchImpl, "School goes to School. Garden things. All except that.");

    expect(within(card("School")).getByText("from office@school.example → School")).toBeInTheDocument();
    expect(within(card("Garden")).getByLabelText("The AI at home goes by this:")).toHaveValue("plants and seeds");
    expect(screen.getByText("Lumogis couldn't turn this into a rule:")).toBeInTheDocument();
    expect(screen.getByText("All except that")).toBeInTheDocument();
    expect(screen.getByText("Lumogis can't do exceptions yet. Check this one.")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "What Lumogis read" })).toHaveFocus();
    expect(api.sent("own-words/save")).toEqual([]);

    fireEvent.change(within(card("Garden")).getByLabelText("The AI at home goes by this:"), {
      target: { value: "plants" },
    });
    await userEvent.click(within(card("Garden")).getByRole("combobox", { name: "Category of Garden" }));
    await userEvent.click(await screen.findByRole("option", { name: "People" }));
    expect(api.sent("own-words/save")).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved 2 labels and 1 rule.")).toBeInTheDocument();
    expect(api.sent("own-words/save")).toEqual([
      {
        categories: [{ slug: "garden", label: "Garden", parent: "family_personal", hint: "plants" }],
        rules: [{ slug: "school", match: { sender: ["office@school.example"] } }],
      },
    ]);
    // What wasn't understood stays listed.
    expect(screen.getByText("All except that")).toBeInTheDocument();
  });

  it("asks which sender is meant, takes a typed address, and keeps the rest as description", async () => {
    const api = ownWordsApi({
      read: () => ({
        places: [
          place("House", {
            senders: [
              { said: "the energy company", picks: [pick("a@sun.example", "Sun"), pick("b@wind.example", "Wind", 1)] },
              { said: "the plumber", picks: [] },
            ],
          }),
        ],
      }),
    });
    await readText(api.fetchImpl, "Energy and plumber bills go to House.");

    const house = card("House");
    expect(within(house).getByText(/Which of these do you mean\?/)).toBeInTheDocument();
    expect(within(house).getByText(/Nobody by that name has written to you yet/)).toBeInTheDocument();
    for (const box of within(house).getAllByRole("checkbox")) expect(box).not.toBeChecked();
    expect(within(house).getByLabelText("The AI at home goes by this:")).toHaveValue(
      "Energy and plumber bills go to House",
    );
    expect(within(house).queryByRole("list", { name: "Rules for House" })).toBeNull();

    await userEvent.click(within(house).getByRole("checkbox", { name: /Wind · b@wind\.example · 1 mail/ }));
    await userEvent.click(within(house).getAllByRole("button", { name: "Type an address" })[1]);
    await userEvent.type(within(house).getByLabelText("Address for the plumber"), "joe@pipes.example");
    // Both answered: no description is needed.
    expect(within(house).queryByLabelText("The AI at home goes by this:")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.sent("own-words/save")).toEqual([
        {
          categories: [{ slug: "house", label: "House", parent: "admin" }],
          rules: [{ slug: "house", match: { sender: ["b@wind.example", "joe@pipes.example"] } }],
        },
      ]),
    );
  });

  it("lists a sentence that couldn't be read, keeps the others, and reads it again", async () => {
    let broken = true;
    const api = ownWordsApi({
      read: (text) =>
        text === "Two" && broken
          ? { fail: [503, "model_busy"] }
          : { places: [place(text)] },
    });
    await readText(api.fetchImpl, "One. Two. Three.");
    expect(card("One")).toBeInTheDocument();
    expect(card("Three")).toBeInTheDocument();
    expect(screen.getByText("This couldn't be read, try again.")).toBeInTheDocument();
    broken = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again: Two" }));
    await waitFor(() => expect(card("Two")).toBeInTheDocument());
    expect(screen.queryByText("This couldn't be read, try again.")).toBeNull();
  });

  it("says when there is no AI at home, and lists what wasn't read", async () => {
    const api = ownWordsApi({ read: () => ({ fail: [503, "no_local_model"] }) });
    await readText(api.fetchImpl, "One. Two.");
    expect(
      screen.getByText("This needs an AI model at home. You can still add labels and rules by hand."),
    ).toBeInTheDocument();
    expect(screen.getAllByText("This couldn't be read, try again.")).toHaveLength(2);
    expect(api.sent("own-words/read")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("stops, and lists the sentences not read", async () => {
    const api = ownWordsApi({ read: (text) => ({ places: [place(text)] }) });
    const real = api.fetchImpl;
    let release = () => {};
    const held = new Promise<void>((r) => (release = r));
    const fetchImpl = (async (input: RequestInfo, init?: RequestInit) => {
      if (String(init?.body).includes("Two")) await held;
      return real(input, init);
    }) as typeof fetch;
    fireEvent.change(await open(fetchImpl), { target: { value: "One. Two. Three." } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    expect(await screen.findByText("Reading sentence 2 of 3…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(card("One")).toBeInTheDocument();
    expect(screen.getAllByText("This couldn't be read, try again.")).toHaveLength(2);
  });

  it("Cancel while reading leaves nothing behind", async () => {
    const api = ownWordsApi({ read: (text) => ({ places: [place(text)] }) });
    let release = () => {};
    const held = new Promise<void>((r) => (release = r));
    const fetchImpl = (async (input: RequestInfo, init?: RequestInit) => {
      if (String(init?.body).includes("Two")) await held;
      return api.fetchImpl(input, init);
    }) as typeof fetch;
    fireEvent.change(await open(fetchImpl), { target: { value: "One. Two." } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    await screen.findByText("Reading sentence 2 of 2…");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    release();
    await waitFor(() => expect(api.sent("own-words/read")).toHaveLength(2));
    expect(screen.queryByRole("list", { name: "To check" })).toBeNull();
    expect(screen.queryByText("This couldn't be read, try again.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("asks for two parts above twenty sentences", async () => {
    const api = ownWordsApi();
    fireEvent.change(await open(api.fetchImpl), { target: { value: "Go. ".repeat(21) } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    expect(screen.getByText("Please do this in two parts.")).toBeInTheDocument();
    expect(api.sent("own-words/read")).toEqual([]);
  });

  it("keeps the list when saving fails", async () => {
    const api = ownWordsApi({
      read: () => ({ places: [place("Garden")] }),
      save: [422, "too_many_rules"],
    });
    await readText(api.fetchImpl, "A label Garden.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/You have too many rules/)).toBeInTheDocument();
    expect(card("Garden")).toBeInTheDocument();
  });

  it("shows older mail, moves only the ticked ones, and undoes", async () => {
    const api = ownWordsApi({
      read: () => ({
        places: [place("School", { slug: "school", values: [pick("office@school.example", "")] })],
      }),
      older: [mail("m1", "Sports day"), mail("m2", "Term dates"), mail("m3", "Keep me")],
    });
    await readText(api.fetchImpl, "School mail to School.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    expect(screen.getByText("They leave your inbox for the folder Admin.")).toBeInTheDocument();
    expect(api.sent("email/moves")).toEqual([]);
    await userEvent.click(screen.getByRole("checkbox", { name: /Keep me/ }));
    await userEvent.click(screen.getByRole("button", { name: "Move 2 mails" }));

    const moved = await screen.findByTestId("move-offer");
    expect(moved).toHaveTextContent("Moved 2 mails to School.");
    expect(api.sent("email/moves")).toEqual([{ signal_ids: ["m1", "m2"], to: "school" }]);
    await userEvent.click(within(moved).getByRole("button", { name: "Undo" }));
    expect(await within(moved).findByText("Undone.")).toBeInTheDocument();
  });

  it("adds a rule by sender by hand, one per kind, and says how much mail matches", async () => {
    const api = ownWordsApi();
    await open(api.fetchImpl);
    fireEvent.change(screen.getByLabelText("Sender"), {
      target: { value: "office@school.example, club.example" },
    });
    expect(await screen.findByText("14 mails you already have match this.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("combobox", { name: "Rule label" }));
    await userEvent.click(await screen.findByRole("option", { name: "School" }));
    await userEvent.click(screen.getByRole("button", { name: "Add rule" }));
    expect(await screen.findByText("Saved 2 rules.")).toBeInTheDocument();
    expect(api.sent("own-words/save")).toEqual([
      {
        categories: [],
        rules: [
          { slug: "school", match: { sender: ["office@school.example"] } },
          { slug: "school", match: { sender_domain: ["club.example"] } },
        ],
      },
    ]);
  });

  it("says once what an unknown sender's mail is, until an address is chosen", async () => {
    // As the server: nobody by that name, so `about` is the sentence without the label.
    const api = ownWordsApi({
      read: () => ({
        places: [
          place("House", { senders: [{ said: "the plumber", picks: [] }], about: "Bills from the plumber" }),
        ],
      }),
    });
    await readText(api.fetchImpl, "Bills from the plumber go to House.");
    const house = card("House");
    expect(within(house).getByLabelText("The AI at home goes by this:")).toHaveValue("Bills from the plumber");
    await userEvent.click(within(house).getByRole("button", { name: "Type an address" }));
    await userEvent.type(within(house).getByLabelText("Address for the plumber"), "joe@pipes.example");
    expect(within(house).queryByLabelText("The AI at home goes by this:")).toBeNull();
  });

  it("leaves the focus where the user went while it was reading", async () => {
    const api = ownWordsApi({ read: (text) => ({ places: [place(text)] }) });
    const { fetchImpl, release } = holding(api.fetchImpl, "/own-words/read");
    const box = await open(fetchImpl);
    fireEvent.change(box, { target: { value: "One." } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    await userEvent.click(screen.getByLabelText("Sender"));
    release();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
    expect(screen.getByLabelText("Sender")).toHaveFocus();
  });

  it("forgets the last saved message and error when it reads again", async () => {
    const api = ownWordsApi({ read: (text) => ({ places: [place(text)] }) });
    await readText(api.fetchImpl, "One.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved 1 label.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("What should go where?"), { target: { value: "Two." } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    await waitFor(() => expect(card("Two")).toBeInTheDocument());
    expect(screen.queryByText("Saved 1 label.")).toBeNull();
  });

  it("forgets the save error when it reads again", async () => {
    const api = ownWordsApi({ read: (text) => ({ places: [place(text)] }), save: [422, "too_many_rules"] });
    await readText(api.fetchImpl, "One.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/You have too many rules/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
    expect(screen.queryByText(/You have too many rules/)).toBeNull();
  });

  it("holds the cards and Read it while saving", async () => {
    const at = pick("office@school.example", "Office");
    const api = ownWordsApi({ read: () => ({ places: [place("Garden", { values: [at] })] }) });
    const { fetchImpl, release } = holding(api.fetchImpl, "/own-words/save");
    await readText(fetchImpl, "Office mail to Garden.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const garden = card("Garden");
    await waitFor(() => expect(within(garden).getByLabelText("Name")).toBeDisabled());
    expect(within(garden).getByRole("button", { name: "Remove Garden" })).toBeDisabled();
    await userEvent.click(within(garden).getByRole("checkbox"));
    expect(within(garden).getByRole("checkbox")).toBeChecked();
    expect(screen.getByRole("button", { name: "Read it" })).toBeDisabled();
    release();
    expect(await screen.findByText("Saved 1 label and 1 rule.")).toBeInTheDocument();
  });

  it("looks at the lists of mail again after moving older mail", async () => {
    const fetched = { signals: 0, recent: 0 };
    function Lists() {
      useQuery({ queryKey: ["email", "signals"], queryFn: async () => ++fetched.signals });
      useQuery({ queryKey: ["email", "moves", "recent"], queryFn: async () => ++fetched.recent });
      return null;
    }
    const api = ownWordsApi({
      read: () => ({
        places: [place("School", { slug: "school", values: [pick("office@school.example", "")] })],
      }),
      older: [mail("m1", "Sports day")],
    });
    fireEvent.change(await open(api.fetchImpl, <Lists />), { target: { value: "School mail to School." } });
    await userEvent.click(screen.getByRole("button", { name: "Read it" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save" }));
    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    expect(fetched).toEqual({ signals: 1, recent: 1 });
    await userEvent.click(screen.getByRole("button", { name: "Move 1 mail" }));
    await waitFor(() => expect(fetched).toEqual({ signals: 2, recent: 2 }));
  });

  it("starts each saved result afresh", async () => {
    const drafts = () =>
      addPlaces([], [place("School", { slug: "school", values: [pick("a@s.example", "")] })], "x", false);
    function Again() {
      const [list, setList] = useState(drafts);
      return (
        <>
          <button type="button" onClick={() => setList(drafts())}>Again</button>
          <OwnWordsList drafts={list} setDrafts={setList} items={ITEMS} onCancel={() => {}} />
        </>
      );
    }
    const api = ownWordsApi({ older: [mail("m1", "Sports day")] });
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl: api.fetchImpl });
    render(
      <AuthProvider client={client} tokens={store} skipRefreshOnMount>
        <Again />
      </AuthProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Save" }));
    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    await userEvent.click(screen.getByRole("button", { name: "Move 1 mail" }));
    expect(await screen.findByTestId("move-offer")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Again" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("button", { name: "Show them" })).toBeInTheDocument();
    expect(screen.queryByTestId("move-offer")).toBeNull();
  });

  it("adds a rule by words by hand the same way, and offers the older mail", async () => {
    const api = ownWordsApi({ older: [mail("m1", "Field trip")] });
    await open(api.fetchImpl);
    fireEvent.change(screen.getByLabelText("Subject contains"), { target: { value: "trip" } });
    await userEvent.click(screen.getByRole("combobox", { name: "Rule label" }));
    await userEvent.click(await screen.findByRole("option", { name: "School" }));
    await userEvent.click(screen.getByRole("button", { name: "Add rule" }));
    expect(await screen.findByText("Saved 1 rule.")).toBeInTheDocument();
    expect(api.sent("own-words/save")).toEqual([
      { categories: [], rules: [{ slug: "school", match: { subject_contains: ["trip"] } }] },
    ]);
    expect(await screen.findByRole("button", { name: "Show them" })).toBeInTheDocument();
    expect(screen.getByLabelText("Subject contains")).toHaveValue("");
  });
});
