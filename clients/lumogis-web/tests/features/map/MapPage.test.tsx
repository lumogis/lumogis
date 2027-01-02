// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The page, its panel, search and list. jsdom has no canvas, which is also the case of a
// browser that cannot draw: the page then shows the list.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Fragment, StrictMode } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../../src/api/client";
import { MAP_QUERY_KEY, type KnowledgeMapResponse } from "../../../src/api/knowledgeMap";
import { LIST_PAGE, MapList } from "../../../src/features/map/MapList";
import { MapPage } from "../../../src/features/map/MapPage";
import { answer, model } from "./mapFixtures";
import { mapClient } from "./mapSupport";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client }), useUser: () => ({ id: "u1", role: "user" }) }));

const BODY = answer(
  [
    { id: "anna", name: "Anna", x: 0, y: 0 },
    { id: "ben", name: "Ben", x: 120, y: 0 },
    { id: "club", name: "<img src=x>", kind: "org", x: 240, y: 0 },
    { id: "lone", name: "Lone", kind: "concept", x: 900, y: 0 },
  ],
  [["anna", "ben"], ["anna", "ben"], ["ben", "club"], ["lone"]],
);

function Back(): JSX.Element {
  const navigate = useNavigate();
  const { search } = useLocation();
  return (
    <>
      <button type="button" onClick={() => navigate(-1)}>
        go back
      </button>
      <p data-testid="address">{search}</p>
    </>
  );
}

function open(body: KnowledgeMapResponse | number = BODY, address = "/map") {
  let current = body;
  const api = mapClient(() => current);
  client = api.client;
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const visit = (Mode: typeof Fragment | typeof StrictMode = Fragment) =>
    render(
      <Mode>
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={[address]}>
            <MapPage />
            <Back />
          </MemoryRouter>
        </QueryClientProvider>
      </Mode>,
    );
  const view = visit();
  return {
    ...api,
    queryClient,
    visit,
    view,
    refetch: () => act(() => queryClient.refetchQueries({ queryKey: MAP_QUERY_KEY })),
    answerWith: (next: KnowledgeMapResponse) => {
      current = next;
    },
  };
}

const panel = () => screen.getByTestId("map-panel");
const frame = () => screen.getByRole("complementary", { name: "Details" }).parentElement!;
const announced = () => document.querySelector("[aria-live=polite]")!.textContent;
/** A canvas that exists but has no size in jsdom, so nothing is drawn on it. */
const withCanvas = () => vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({} as CanvasRenderingContext2D);

/** BODY with Ben renamed and one new entry that has no place yet. */
const CHANGED = answer(
  [
    { id: "anna", name: "Anna", x: 0, y: 0 },
    { id: "ben", name: "Benjamin", x: 120, y: 0 },
    { id: "club", name: "<img src=x>", kind: "org", x: 240, y: 0 },
    { id: "lone", name: "Lone", kind: "concept", x: 900, y: 0 },
    { id: "new", name: "Newcomer" },
  ],
  [["anna", "ben"], ["anna", "ben"], ["ben", "club"], ["lone"], ["new", "anna"]],
);

beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
});

describe("MapPage", () => {
  it("gives the map more room while nothing is chosen, and drops the kind buttons once the trail shows", async () => {
    // A canvas that exists but has no size in jsdom, so nothing is drawn on it.
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({} as CanvasRenderingContext2D);
    open();
    const user = userEvent.setup();
    const kinds = await screen.findByRole("group", { name: "Kinds to show" });
    const frame = screen.getByRole("complementary", { name: "Details" }).parentElement!;
    expect(frame.className).toContain("[--sheet:28%]");
    await user.click(within(panel()).getByRole("button", { name: "Anna" }));
    expect(frame.className).toContain("[--sheet:40%]");
    expect(kinds).not.toHaveClass("hidden");
    await user.click(within(panel()).getAllByRole("button", { name: "Ben" })[0]!);
    expect(screen.getByRole("navigation", { name: "Where you have been" })).toBeInTheDocument();
    expect(kinds).toHaveClass("hidden", "lg:flex");
    await user.click(screen.getByRole("button", { name: "Show the whole map" }));
    expect(kinds).not.toHaveClass("hidden");
    expect(frame.className).toContain("[--sheet:28%]");
  });

  it.each([
    ["an entry", ["Organisations"], "img"],
    ["an item, by its home entry", ["Organisations"], "Title 2"],
  ])("switches the kind of %s back on when it is chosen", async (_, kinds, text) => {
    withCanvas();
    const user = userEvent.setup();
    open();
    const group = await screen.findByRole("group", { name: "Kinds to show" });
    const button = (name: string) => within(group).getByRole("button", { name });
    for (const kind of kinds) await user.click(button(kind));
    await user.type(screen.getByRole("combobox", { name: "Find on the map" }), `${text}{Enter}`);
    for (const kind of kinds) expect(button(kind)).toHaveAttribute("aria-pressed", "true");
    // Switching it off again holds: only a new choice switches it on.
    await user.click(button(kinds[0]!));
    expect(button(kinds[0]!)).toHaveAttribute("aria-pressed", "false");
  });

  it("switches the kinds of a whole way back on", async () => {
    withCanvas();
    const user = userEvent.setup();
    // Both ends are people, the middle is an organisation, and the first item's home is a project off the way.
    const body = answer(
      [
        { id: "anna", name: "Anna" },
        { id: "mid", name: "Mid", kind: "org" },
        { id: "cara", name: "Cara" },
        { id: "desk", name: "Desk", kind: "project" },
        { id: "lone", name: "Lone", kind: "concept" },
      ],
      [["anna", "mid", "desk"], ["mid", "cara"], ["anna"], ["lone"]],
    );
    open(body, "/map?entry=anna");
    const group = await screen.findByRole("group", { name: "Kinds to show" });
    const buttons = ["People", "Organisations", "Projects", "Concepts"].map((name) => within(group).getByRole("button", { name }));
    for (const button of buttons) await user.click(button);
    await user.click(within(panel()).getByRole("button", { name: "Show the way to …" }));
    await user.type(screen.getByRole("combobox", { name: "Show the way to" }), "cara{Enter}");
    expect(buttons.map((b) => b.getAttribute("aria-pressed"))).toEqual(["true", "true", "true", "false"]);
  });

  it("shows the new name on the next visit, and after an entry page invalidated the entries", async () => {
    const api = open();
    await screen.findByRole("button", { name: /^Ben / });
    api.view.unmount();
    api.answerWith(CHANGED);
    api.visit();
    expect(await screen.findByRole("button", { name: /^Benjamin / })).toBeInTheDocument();
    await api.queryClient.invalidateQueries({ queryKey: ["kg", "entities"] });
    expect(api.queryClient.getQueryCache().find({ queryKey: MAP_QUERY_KEY })!.queryKey.slice(0, 2)).toEqual(["kg", "entities"]);
  });

  it("starts a return to the page from the server's places, as arranged on another device", async () => {
    const api = open();
    await screen.findByTestId("map-list");
    api.view.unmount();
    await act(() => new Promise<void>((r) => setTimeout(r, 0)));
    // Arranged again elsewhere, far from the old places, and there is one new entry.
    api.answerWith({ ...CHANGED, entries: CHANGED.entries.map((e) => (e.x == null ? e : { ...e, x: e.x + 20_000 })) });
    api.visit(StrictMode);
    await vi.waitFor(() => expect(api.puts).toHaveLength(1));
    expect(api.puts[0]!.places.map((p) => p.id)).toEqual(["new"]);
    expect(api.puts[0]!.places[0]!.x).toBeGreaterThan(15_000);
  });

  it("keeps the same canvas when a refetch brings a new entry", async () => {
    withCanvas();
    const api = open();
    const canvas = await screen.findByTestId("map-canvas");
    api.answerWith(CHANGED);
    await api.refetch();
    expect(await screen.findByText(/^5 entries/)).toBeInTheDocument();
    expect(screen.getByTestId("map-canvas")).toBe(canvas);
  });

  it("leaves the panel and a low sheet alone when only the answer changes", async () => {
    withCanvas();
    const user = userEvent.setup();
    const api = open(BODY, "/map?entry=anna");
    await screen.findByTestId("map-canvas");
    const grab = screen.getByRole("button", { name: "Make this panel larger or smaller" });
    await user.click(grab);
    await user.click(grab);
    expect(frame().className).toContain("[--sheet:3.25rem]");
    const scrolled = vi.fn();
    Object.defineProperty(grab.parentElement!, "scrollTop", { configurable: true, get: () => 100, set: scrolled });
    api.answerWith(CHANGED);
    await api.refetch();
    await within(panel()).findAllByRole("button", { name: "Newcomer" });
    expect(frame().className).toContain("[--sheet:3.25rem]");
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("moves focus to the panel's heading when the choice was made in the panel", async () => {
    const user = userEvent.setup();
    open(BODY, "/map?entry=anna");
    const companion = (await screen.findAllByTestId("map-companion"))[0]!;
    within(companion).getByRole("button", { name: "Ben" }).focus();
    await user.keyboard("{Enter}");
    expect(within(panel()).getByRole("heading", { level: 2, name: "Ben" })).toHaveFocus();
    await user.click(within(panel()).getByRole("button", { name: "Show the way to …" }));
    await user.type(screen.getByRole("combobox", { name: "Show the way to" }), "img{Enter}");
    expect(within(panel()).getByRole("heading", { level: 2, name: "Ben to <img src=x>" })).toHaveFocus();
  });

  it("leaves focus where it is for a choice made outside the panel", async () => {
    const user = userEvent.setup();
    open();
    const box = await screen.findByRole("combobox", { name: "Find on the map" });
    await user.type(box, "Anna{Enter}");
    expect(box).toHaveFocus();
  });

  it("scrolls the highlighted result into view and reopens a dismissed list with the arrow down", async () => {
    const user = userEvent.setup();
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    try {
      open();
      const box = await screen.findByRole("combobox", { name: "Find on the map" });
      await user.type(box, "title{ArrowDown}");
      expect(scroll.mock.contexts.at(-1)).toBe(screen.getAllByRole("option")[1]);
      expect(scroll).toHaveBeenLastCalledWith({ block: "nearest" });
      await user.keyboard("{Escape}");
      expect(box).toHaveAttribute("aria-expanded", "false");
      await user.keyboard("{ArrowDown}");
      expect(box).toHaveAttribute("aria-expanded", "true");
      expect(screen.getAllByRole("option")[0]).toHaveAttribute("aria-selected", "true");
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it.each([
    ["/map?entry=gone", "That entry is not on the map."],
    ["/map?item=note:gone", "That item is not on the map."],
    ["/map?entry=anna&to=gone", "That entry is not on the map."],
  ])("announces what the panel says for %s", async (address, text) => {
    open(BODY, address);
    await screen.findByTestId("map-panel");
    expect(within(panel()).getByText(text)).not.toHaveAttribute("role");
    expect(announced()).toBe(text);
  });

  it("shows loading, then the list when the browser cannot draw", async () => {
    open();
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(await screen.findByTestId("map-list")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "List" })).toBeDisabled();
    expect(screen.getByRole("heading", { level: 1, name: "Map" })).toBeInTheDocument();
  });

  it("says what fills an empty map and links to the Library", async () => {
    open(answer([], []));
    expect(await screen.findByText("Nothing on the map yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add documents" })).toHaveAttribute("href", "/documents");
  });

  it("offers Try again after an error", async () => {
    const api = open(503);
    expect(await screen.findByText("Couldn't load the map.")).toBeInTheDocument();
    api.answerWith(BODY);
    await userEvent.setup().click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByTestId("map-panel")).toBeInTheDocument();
  });

  it("says when the map is cut off", async () => {
    open({ ...BODY, entries_total: 5000 });
    expect(await screen.findByText(/The map shows the 3,000 entries mentioned most/)).toBeInTheDocument();
  });

  it("chooses from the list, says why things are linked, announces it, and Back walks back", async () => {
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: /^Ben / }));
    expect(within(panel()).getByRole("heading", { level: 2, name: "Ben" })).toBeInTheDocument();
    expect(screen.getByText("Ben chosen")).toHaveAttribute("aria-live", "polite");
    const rows = within(panel()).getAllByTestId("map-companion");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole("button", { name: "Anna" })).toBeInTheDocument();
    expect(within(rows[0]!).getByText(/^Together in 1 document and 1 chat · last found /)).toBeInTheDocument();
    expect(within(panel()).getByRole("link", { name: "Open entry" })).toHaveAttribute("href", "/entities/ben");

    await user.click(within(rows[0]!).getByRole("button", { name: "Anna" }));
    expect(screen.getByTestId("address")).toHaveTextContent("?entry=anna");
    await user.click(screen.getByRole("button", { name: "go back" }));
    expect(within(panel()).getByRole("heading", { level: 2, name: "Ben" })).toBeInTheDocument();
  });

  it("shows an item with what is in it, what is related and a way to open it", async () => {
    open(BODY, "/map?item=document:r0");
    expect(await screen.findByRole("heading", { level: 2, name: "Title 0" })).toBeInTheDocument();
    expect(within(panel()).getByText(/^Read by Lumogis on /)).toBeInTheDocument();
    expect(within(panel()).getByRole("link", { name: "Open" })).toHaveAttribute("href", "/documents/r0");
    expect(within(panel()).getByText("Both mention Anna and Ben")).toBeInTheDocument();
  });

  it("shows the way between two entries, picked with the keyboard", async () => {
    const user = userEvent.setup();
    open(BODY, "/map?entry=anna");
    await user.click(await screen.findByRole("button", { name: "Show the way to …" }));
    await user.type(screen.getByRole("combobox", { name: "Show the way to" }), "img{Enter}");
    expect(screen.getByTestId("address")).toHaveTextContent("?entry=anna&to=club");
    expect(within(panel()).getByText("2 steps.")).toBeInTheDocument();
    expect(within(panel()).getAllByTestId("map-hop")).toHaveLength(2);
    // Names are text, never markup.
    expect(document.querySelector("img")).toBeNull();
  });

  it("says when there is no way", async () => {
    open(BODY, "/map?entry=anna&to=lone");
    expect(await screen.findByText("No way found between Anna and Lone.")).toBeInTheDocument();
  });

  it("says when the address points at something not on the map and offers the entry", async () => {
    open(BODY, "/map?entry=gone");
    expect(within(await screen.findByTestId("map-panel")).getByText("That entry is not on the map.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the entry" })).toHaveAttribute("href", "/entities/gone");
  });

  it("searches names and titles with the keyboard", async () => {
    const user = userEvent.setup();
    open();
    const box = await screen.findByRole("combobox", { name: "Find on the map" });
    await user.type(box, "title");
    expect(screen.getAllByRole("option")).toHaveLength(4);
    await user.keyboard("{ArrowDown}{Enter}");
    expect(screen.getByTestId("address")).toHaveTextContent("?item=chat%3Ar1");
    await user.type(box, "zzz");
    expect(screen.getByText("Nothing found")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(box).toHaveAttribute("aria-expanded", "false");
  });

  it("asks before arranging again, and only then saves with replace", async () => {
    const user = userEvent.setup();
    const api = open();
    await screen.findByTestId("map-panel");
    await user.click(screen.getByRole("button", { name: "Map options" }));
    await user.click(await screen.findByRole("menuitem", { name: "Arrange again" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Everything will move");
    expect(api.puts).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Arrange again" }));
    await vi.waitFor(() => expect(api.puts).toHaveLength(1));
    expect(api.puts[0]!.replace).toBe(true);
  });
});

describe("MapList", () => {
  it("lists by kind with counts, filters, and shows more", async () => {
    const user = userEvent.setup();
    const ids = Array.from({ length: LIST_PAGE + 5 }, (_, i) => `entry ${i}`);
    const onPick = vi.fn();
    render(<MapList model={model(ids, ids.map((id) => [id]))} onPick={onPick} />);
    expect(screen.getByRole("heading", { name: `People (${LIST_PAGE + 5})` })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(LIST_PAGE);
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(LIST_PAGE + 5);
    await user.type(screen.getByRole("searchbox", { name: "Filter by name" }), "entry 7");
    await user.click(screen.getByRole("button", { name: "entry 7 1 item" }));
    expect(onPick).toHaveBeenCalledWith("entry 7");
  });
});
