// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ENDINGS } from "../../extension/src/copy";
import { Panel } from "../../extension/src/Panel";
import type { RunInput, RunResult } from "../../extension/src/run";
import { codeFor, fakeChrome, KEY } from "./fakeChrome";

const run = vi.hoisted(() => vi.fn());
vi.mock("../../extension/src/run", () => ({ runSearch: run }));

const connected = { connection: { origin: "http://home.test", key: KEY } };
const done: RunResult = {
  ending: "done",
  offers: [{ title: "Red <b>bike</b>", priceText: "$80", price: 80, links: ["https://www.facebook.com/marketplace/item/1"], warnings: ["works_not_said"] }],
  leftOut: [{ title: "Old bike", priceText: "$5", price: 5, links: ["https://www.facebook.com/marketplace/item/2"], reason: "sold", warnings: [] }],
};

function homeAnswers(status: object = { api: 1, model: "Gemma", model_tested: true }, code = 200): void {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(status), { status: code })));
}

async function noViolations(): Promise<void> {
  const { violations } = await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
  expect(violations.map((v) => v.id)).toEqual([]);
}

async function ask(words = "bike"): Promise<ReturnType<typeof userEvent.setup>> {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Search for"), words);
  await user.click(screen.getByRole("button", { name: "Search" }));
  return user;
}

afterEach(() => {
  vi.unstubAllGlobals();
  run.mockReset();
});

describe("the panel", () => {
  it("connects with a code", async () => {
    const { local } = fakeChrome();
    homeAnswers();
    const user = userEvent.setup();
    render(<Panel />);
    await user.type(await screen.findByLabelText("Connection code"), codeFor({ a: "http://home.test", k: KEY }));
    await noViolations();
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByLabelText("Search for")).toBeInTheDocument();
    expect(local.connection).toBeDefined();
  });

  it("warns before the first search on a site, and \"Not now\" asks Chrome for nothing", async () => {
    const { calls } = fakeChrome({ local: connected });
    homeAnswers();
    render(<Panel />);
    const user = await ask();
    expect(screen.getByRole("heading", { name: "Before you search here" })).toHaveFocus();
    expect(screen.getByRole("note")).toHaveTextContent("Facebook Marketplace doesn't want programs in its pages.");
    await noViolations();
    await user.click(screen.getByRole("button", { name: "Not now" }));
    expect(calls).toEqual([]);
    expect(run).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Search for")).toHaveValue("bike");
  });

  it("searches after \"Search here anyway\", shows the result as text with checked links, and warns once", async () => {
    const { calls } = fakeChrome({ local: connected });
    homeAnswers();
    run.mockResolvedValue(done);
    render(<Panel />);
    const user = await ask();
    await user.click(screen.getByRole("button", { name: "Search here anyway" }));
    expect(await screen.findByRole("heading", { name: "Result" })).toBeInTheDocument();
    expect(calls.slice(0, 2)).toEqual(["ask https://www.facebook.com/*", "store told"]);
    expect((run.mock.calls[0][0] as RunInput).wish).toEqual({ words: "bike", maxPrice: null, distanceKm: null, must: "" });
    expect(screen.getByText("Red <b>bike</b>")).toBeInTheDocument();
    expect(screen.getByText("The text doesn't say whether it works")).toBeInTheDocument();
    expect(screen.getByText("Already sold or reserved")).toBeInTheDocument();
    expect(screen.getByText("Left out (1)")).toBeInTheDocument();
    const link = screen.getAllByRole("link", { name: "Open offer" })[0];
    expect(link).toHaveAttribute("href", "https://www.facebook.com/marketplace/item/1");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    await noViolations();

    await user.click(screen.getByRole("button", { name: "New search" }));
    await user.click(screen.getByRole("button", { name: "Search" }));
    await screen.findByRole("heading", { name: "Result" });
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("starts one run for two quick presses", async () => {
    const { chrome } = fakeChrome({ local: { ...connected, told: ["www.facebook.com"] } });
    homeAnswers();
    run.mockResolvedValue(done);
    let answer = (_granted: boolean): void => {};
    chrome.permissions.request.mockImplementation(() => new Promise<boolean>((resolve) => (answer = resolve)));
    render(<Panel />);
    const user = await ask();
    await user.click(screen.getByRole("button", { name: "Search" }));
    answer(true);
    await screen.findByRole("heading", { name: "Result" });
    expect(chrome.permissions.request).toHaveBeenCalledTimes(1);
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("names a lost connection and a model that doesn't answer among the causes", () => {
    expect(ENDINGS.blocked).toMatch(/internet connection was lost/);
    expect(ENDINGS.no_home_model).toMatch(/isn't answering/);
  });

  it("searches nothing when Chrome refuses the site", async () => {
    fakeChrome({ local: connected, grant: false });
    homeAnswers();
    render(<Panel />);
    const user = await ask();
    await user.click(screen.getByRole("button", { name: "Search here anyway" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Chrome didn't allow this site");
    expect(run).not.toHaveBeenCalled();
  });

  it("refuses a site that isn't one", async () => {
    const { calls } = fakeChrome({ local: connected });
    homeAnswers();
    render(<Panel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: "Another site" }));
    await user.type(screen.getByLabelText("Address of the site"), "http://old.test");
    await ask();
    expect(screen.getByRole("alert")).toHaveTextContent("Only secure sites");
    expect(calls).toEqual([]);
  });

  it("lists an allowed site and gives it back on Remove", async () => {
    const { calls } = fakeChrome({ local: connected, origins: ["http://home.test/*", "https://kleinanzeigen.de/*"] });
    homeAnswers();
    render(<Panel />);
    const user = userEvent.setup();
    expect(await screen.findByRole("radio", { name: "kleinanzeigen.de" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "home.test" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Remove kleinanzeigen.de" }));
    expect(calls).toEqual(["give back https://kleinanzeigen.de/*,https://www.kleinanzeigen.de/*"]);
    await vi.waitFor(() => expect(screen.queryByRole("radio", { name: "kleinanzeigen.de" })).toBeNull());
  });

  it("goes back to Facebook when the picked site is removed", async () => {
    fakeChrome({ local: connected, origins: ["https://kleinanzeigen.de/*"] });
    homeAnswers();
    render(<Panel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: "kleinanzeigen.de" }));
    await user.click(screen.getByRole("button", { name: "Remove kleinanzeigen.de" }));
    await vi.waitFor(() => expect(screen.getByRole("radio", { name: "Facebook Marketplace" })).toBeChecked());
  });

  it("keeps an always shown site picked when it is removed", async () => {
    fakeChrome({ local: connected, origins: ["https://www.gumtree.com.au/*"] });
    homeAnswers();
    render(<Panel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: "Gumtree" }));
    await user.click(await screen.findByRole("button", { name: "Remove Gumtree" }));
    await vi.waitFor(() => expect(screen.queryByRole("button", { name: "Remove Gumtree" })).toBeNull());
    expect(screen.getByRole("radio", { name: "Gumtree" })).toBeChecked();
  });

  it("keeps the connection when home doesn't accept it, and says what to do", async () => {
    const { local } = fakeChrome({ local: { ...connected, told: ["www.facebook.com"] } });
    homeAnswers(undefined, 401);
    run.mockResolvedValueOnce({ ending: "disconnected", offers: [], leftOut: [] }).mockResolvedValue(done);
    render(<Panel />);
    expect(await screen.findByRole("alert")).toHaveTextContent(ENDINGS.disconnected);
    expect(local.connection).toBeDefined();

    const user = await ask();
    expect(await screen.findByText(ENDINGS.disconnected)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Result" })).toBeInTheDocument();
    expect(local.connection).toBeDefined();

    // The next run gets through: nothing is left to say.
    await user.click(screen.getByRole("button", { name: "New search" }));
    await user.click(screen.getByRole("button", { name: "Search" }));
    await screen.findByText("Done.");
    await user.click(screen.getByRole("button", { name: "New search" }));
    expect(screen.queryByText(ENDINGS.disconnected)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByLabelText("Connection code")).toBeInTheDocument();
    expect(local.connection).toBeUndefined();
  });

  it("says that a code wasn't accepted", async () => {
    const { local } = fakeChrome();
    homeAnswers(undefined, 401);
    const user = userEvent.setup();
    render(<Panel />);
    await user.type(await screen.findByLabelText("Connection code"), codeFor({ a: "http://home.test", k: KEY }));
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis didn't accept this code.");
    expect(local.connection).toBeUndefined();
  });

  it("does nothing with a home of another version", async () => {
    fakeChrome({ local: connected });
    homeAnswers({ api: 2, model: "m", model_tested: true });
    render(<Panel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("don't fit together");
    expect(screen.queryByLabelText("Search for")).toBeNull();
  });

  it("says when there is no model at home, or an untested one", async () => {
    fakeChrome({ local: connected });
    homeAnswers({ api: 1, model: "Other", model_tested: false });
    render(<Panel />);
    expect(await screen.findByText("This model hasn't been tested for reading offers. Check each one.")).toBeInTheDocument();
  });

  it("has a switch for searches from chat, off at first, which Disconnect turns off", async () => {
    const { local, alarms } = fakeChrome({ local: connected });
    homeAnswers({ api: 1, model: "Gemma", model_tested: true, searches: true });
    const user = userEvent.setup();
    render(<Panel />);
    const toggle = await screen.findByRole("switch", { name: "Start searches from chat" });
    expect(toggle).not.toBeChecked();
    expect(alarms.size).toBe(0);
    await noViolations();
    await user.click(toggle);
    expect(local.fromChat).toBe(true);
    await waitFor(() => expect(alarms.has("fromChat")).toBe(true));
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByLabelText("Connection code")).toBeInTheDocument();
    expect(local.fromChat).toBeUndefined();
    expect(alarms.size).toBe(0);
  });

  it("hides the switch on a Lumogis that takes no searches from chat", async () => {
    fakeChrome({ local: connected });
    homeAnswers();
    render(<Panel />);
    await screen.findByLabelText("Search for");
    await act(async () => {});
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
