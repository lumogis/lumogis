// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models (LUM-1061): what each role sees, the household default
// picker, and the answer-ratings card (moved from Health and backups, LUM-1047).

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";

const feedback = vi.hoisted(() => ({ done: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("../../../src/copy/feedback", async (orig) => ({
  ...(await orig<typeof import("../../../src/copy/feedback")>()),
  notifyDone: feedback.done,
  notifyError: feedback.error,
  notifyInfo: feedback.info,
}));

import { ModelsView } from "../../../src/features/models/ModelsView";
import { SettingsLayout } from "../../../src/features/settings/SettingsLayout";
import { SettingsPage } from "../../../src/features/settings/SettingsPage";
import { jsonResponse } from "../../helpers/jsonResponse";
import { makeWorld, modelsBody, renderInApp } from "./modelsFixtures";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ModelsView — admin", () => {
  it("shows the default picker, the models with Remove, Add a model, ratings and search ranking", async () => {
    const { fetchImpl } = makeWorld("admin");
    renderInApp(<ModelsView />, fetchImpl);
    const picker = await screen.findByRole("combobox", { name: "New chats start with" });
    await waitFor(() => expect(picker).toHaveTextContent("Llama 3.2 · 3B"));
    expect(await screen.findByRole("button", { name: "Remove Llama 3.2 · 3B" })).toBeInTheDocument();
    const add = screen.getByRole("list", { name: "Models you can add" });
    expect(await within(add).findAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByLabelText("Other model")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "How answers were rated" })).toBeInTheDocument();
    expect(screen.getAllByText("Better search ranking").length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Online AI", level: 2 })).toBeInTheDocument();
    // The level is not on this page any more: no radio group, a link to Settings → Privacy.
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.getByRole("link", { name: "Settings → Privacy" })).toHaveAttribute("href", "/settings/privacy");
  });

  it("names no technical model words (the discovery fixture includes nomic-embed-text)", async () => {
    const { fetchImpl } = makeWorld("admin");
    const { container } = renderInApp(<ModelsView />, fetchImpl);
    await screen.findByRole("button", { name: "Remove Llama 3.2 · 3B" });
    await within(screen.getByRole("list", { name: "Models you can add" })).findAllByRole("listitem");
    expect(container.textContent).not.toMatch(/embedding|nomic|recommended/i);
  });

  it("saves a new household default, says so, and reloads the model list", async () => {
    const { fetchImpl, calls } = makeWorld("admin", (u, m) =>
      u.includes("/admin/models/default") && m === "PUT" ? jsonResponse(200, { default_model_id: "qwen3" }) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const discoveryReads = () => calls.filter((c) => c.url.includes("/ollama/discovery")).length;
    await user.click(await screen.findByRole("combobox", { name: "New chats start with" }));
    const readsBefore = discoveryReads();
    // Only models the admin can use are offered: Claude (no key) is not.
    expect(screen.queryByRole("option", { name: "Claude" })).toBeNull();
    await user.click(await screen.findByRole("option", { name: "Qwen 3 · 4B" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ model_id: "qwen3" }));
    await waitFor(() => expect(feedback.done).toHaveBeenCalledWith("New chats now start with Qwen 3 · 4B."));
    await waitFor(() => expect(calls.filter((c) => c.url.endsWith("/api/v1/models")).length).toBeGreaterThan(1));
    // The standard model block on the same page depends on this choice too.
    await waitFor(() => expect(discoveryReads()).toBeGreaterThan(readsBefore));
  });

  it("words a refused default by its code", async () => {
    const { fetchImpl } = makeWorld("admin", (u, m) =>
      u.includes("/admin/models/default") && m === "PUT" ? jsonResponse(422, { detail: { code: "unknown_model" } }) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("combobox", { name: "New chats start with" }));
    await user.click(await screen.findByRole("option", { name: "Qwen 3 · 4B" }));
    await waitFor(() => expect(feedback.error).toHaveBeenCalled());
    expect(feedback.error.mock.calls[0][0].message).toBe("That model is not on this computer any more.");
  });

  it("shows the first usable model as 'not chosen yet' when no default is stored", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.endsWith("/api/v1/models") ? jsonResponse(200, modelsBody({ default_model_id: null })) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const picker = await screen.findByRole("combobox", { name: "New chats start with" });
    await waitFor(() => expect(picker).toHaveTextContent("Llama 3.2 · 3B (not chosen yet)"));
  });

  it("hides the admin's key form while the household is local only, and shows it when online AI is allowed", async () => {
    const local = makeWorld("admin");
    renderInApp(<ModelsView />, local.fetchImpl);
    await screen.findByRole("heading", { name: "Online AI", level: 2 });
    await waitFor(() => expect(local.calls.some((c) => c.url.includes("/me/privacy-mode"))).toBe(true));
    expect(screen.queryByText("Your AI services")).toBeNull();
    cleanup();
    const online = makeWorld("admin", () => null, "allow_cloud");
    renderInApp(<ModelsView />, online.fetchImpl);
    expect(await screen.findByText("Your AI services")).toBeInTheDocument();
    cleanup();
    // The cleaned level needs a key too (LUM-1125).
    renderInApp(<ModelsView />, makeWorld("admin", () => null, "allow_cleaned").fetchImpl);
    expect(await screen.findByText("Your AI services")).toBeInTheDocument();
    cleanup();
    const lookups = makeWorld("admin", () => null, "allow_lookups");
    renderInApp(<ModelsView />, lookups.fetchImpl);
    await waitFor(() => expect(lookups.calls.some((c) => c.url.includes("/me/privacy-mode"))).toBe(true));
    expect(screen.queryByText("Your AI services")).toBeNull();
  });
});

describe("ModelsView — member", () => {
  it("states the default in one sentence: no picker, no Remove, no Add, no ratings, no search ranking", async () => {
    const { fetchImpl, calls } = makeWorld("user");
    renderInApp(<ModelsView />, fetchImpl);
    expect(
      await screen.findByText("New chats start with Llama 3.2 · 3B. You can pick another model in each chat."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "New chats start with" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
    expect(screen.queryByText("Add a model")).toBeNull();
    expect(screen.queryByRole("region", { name: "How answers were rated" })).toBeNull();
    expect(screen.queryByText("Better search ranking")).toBeNull();
    expect(calls.some((c) => c.url.includes("/api/v1/admin/"))).toBe(false);
  });

  it("says when the household default is not available to them", async () => {
    const { fetchImpl } = makeWorld("user", (u) =>
      u.endsWith("/api/v1/models") ? jsonResponse(200, modelsBody({ default_model_id: "claude" })) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    expect(
      await screen.findByText(
        "New chats start with Claude. You can pick another model in each chat. It isn't available to you.",
      ),
    ).toBeInTheDocument();
  });

  it("a household below Online AI allowed gets the link to Privacy and no key form", async () => {
    for (const level of ["local_only", "allow_lookups"] as const) {
      const { fetchImpl, calls } = makeWorld("user", () => null, level);
      renderInApp(<ModelsView />, fetchImpl);
      const link = await screen.findByRole("link", { name: "Settings → Privacy" });
      expect(link).toHaveAttribute("href", "/settings/privacy");
      await waitFor(() => expect(calls.some((c) => c.url.includes("/me/privacy-mode"))).toBe(true));
      expect(screen.queryByText("Your AI services")).toBeNull();
      expect(screen.queryByRole("switch")).toBeNull();
      expect(screen.queryByRole("radiogroup")).toBeNull();
      cleanup();
    }
  });

  it("with online AI allowed, shows their own keys and no level controls", async () => {
    const { fetchImpl } = makeWorld("user", () => null, "allow_cloud");
    renderInApp(<ModelsView />, fetchImpl);
    expect(await screen.findByText("Your AI services")).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("a stray ?view=household on the page shows no notice and no switch", async () => {
    const { fetchImpl } = makeWorld("user");
    renderInApp(
      <Routes>
        <Route path="/settings" element={<SettingsLayout />}>
          <Route path=":slug" element={<SettingsPage />} />
        </Route>
      </Routes>,
      fetchImpl,
      "/settings/models?view=household",
    );
    expect(await screen.findByRole("heading", { name: "AI models", level: 1 })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Settings → Privacy" })).toBeInTheDocument();
    expect(feedback.info).not.toHaveBeenCalled();
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });
});

describe("answer ratings on the AI models page (LUM-1047)", () => {
  it("shows rating counts with friendly names", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/admin/answer-ratings")
        ? jsonResponse(200, { models: [{ model: "llama", up: 3, down: 1 }, { model: null, up: 0, down: 2 }] })
        : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const card = await screen.findByRole("region", { name: "How answers were rated" });
    const row = await within(card).findByRole("row", { name: /Local · Llama 3\.2 · 3B/ });
    expect(row).toHaveTextContent("31");
    expect(within(card).getByRole("row", { name: /Unknown model/ })).toHaveTextContent("02");
  });

  it("says so when nothing is rated yet", async () => {
    const { fetchImpl } = makeWorld("admin");
    renderInApp(<ModelsView />, fetchImpl);
    expect(await screen.findByText("No answers have been rated yet.")).toBeInTheDocument();
  });
});
