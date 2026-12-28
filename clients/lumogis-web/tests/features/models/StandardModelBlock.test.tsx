// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the standard model block on Settings → AI models, inside the page it shares its
// download with.

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ModelsView } from "../../../src/features/models/ModelsView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { discovery, makeWorld, renderInApp, type Route } from "./modelsFixtures";

afterEach(() => cleanup());

const GEMMA_TAG = "gemma4:12b-it-qat";

function standard(over: Record<string, unknown> = {}) {
  return {
    model_id: "llama",
    label: "Llama 3.2 · 3B",
    source: "existing",
    reason: "existing",
    check_reason: "ok",
    card_too_small: false,
    gemma_installed: true,
    small_installed: true,
    ...over,
  };
}

const onGemma = (over: Record<string, unknown> = {}) =>
  standard({ model_id: "gemma-standard", label: "Gemma 4 12B", source: "admin", ...over });

/** A discovery whose standard block the test can change between reads. */
function world(box: { standard: Record<string, unknown> }, route: Route = () => null) {
  return makeWorld("admin", (url, method, body) => {
    const hit = route(url, method, body);
    if (hit) return hit;
    if (url.includes("/api/v1/admin/ollama/discovery")) {
      return jsonResponse(
        200,
        discovery({
          alias_map: { "llama3.2:3b": "llama", [GEMMA_TAG]: "gemma-standard" },
          standard: box.standard,
        }),
      );
    }
    return null;
  });
}

const block = async () => {
  const heading = await screen.findByRole("heading", { name: "Standard model", level: 2 });
  return within(heading.closest('[data-slot="card"]') as HTMLElement);
};

const job = (status: string) => ({
  job_id: "j1",
  model_name: GEMMA_TAG,
  status,
  progress_pct: 40,
  status_message: null,
  error_message: null,
  qdrant_init_warning: null,
});

describe("StandardModelBlock", () => {
  it("is between the new-chat default and the local models, and members never get it", async () => {
    const box = { standard: standard() };
    renderInApp(<ModelsView />, world(box).fetchImpl);
    await block();
    const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(titles.slice(0, 3)).toEqual(["New chats", "Standard model", "Models on this computer"]);
    cleanup();
    renderInApp(<ModelsView />, makeWorld("user").fetchImpl);
    await screen.findByRole("heading", { name: "Models on this computer" });
    expect(screen.queryByRole("heading", { name: "Standard model" })).toBeNull();
  });

  it("downloads Gemma with progress in one place, then switches and says what follows", async () => {
    const box = { standard: standard({ gemma_installed: false }) };
    let done = false;
    const { fetchImpl, calls } = world(box, (url, method) => {
      if (url.includes("/pull/async")) return jsonResponse(202, { status: "started", job_id: "j1" });
      if (url.endsWith("/pull/jobs/j1")) {
        if (done) box.standard = standard();
        return jsonResponse(200, job(done ? "succeeded" : "running"));
      }
      if (url.endsWith("/admin/ollama/standard") && method === "PUT") {
        box.standard = onGemma();
        return jsonResponse(200, box.standard);
      }
      return null;
    });
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const b = await block();
    expect(b.getByText(/Gemma 4 12B gives much better answers and works with speakers/)).toBeInTheDocument();
    expect(b.queryByRole("button", { name: "Use as the standard model" })).toBeNull();
    await user.click(b.getByRole("button", { name: "Download Gemma 4 12B" }));
    expect(await b.findByRole("progressbar", { name: "Local AI download progress" })).toBeInTheDocument();
    expect(screen.getAllByRole("progressbar", { name: "Local AI download progress" })).toHaveLength(1);
    expect(calls.find((c) => c.url.includes("/pull/async"))?.body).toEqual({ name: GEMMA_TAG });

    done = true;
    const use = await b.findByRole("button", { name: "Use as the standard model" }, { timeout: 4000 });
    const before = calls.filter((c) => c.url.endsWith("/api/v1/models")).length;
    const reads = calls.filter((c) => c.url.includes("/discovery")).length;
    await user.click(use);
    expect(await b.findByText("Background work now uses Gemma 4 12B. So do Auto and speakers.")).toBeInTheDocument();
    expect(b.getByText("The standard model is Gemma 4 12B.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ model_id: "gemma-standard" });
    await waitFor(() => {
      expect(calls.filter((c) => c.url.endsWith("/api/v1/models")).length).toBeGreaterThan(before);
      expect(calls.filter((c) => c.url.includes("/discovery")).length).toBeGreaterThan(reads);
    });
  });

  it("with another household default: says so and sets Gemma there too", async () => {
    const box = { standard: standard() };
    const { fetchImpl, calls } = world(box, (url, method) => {
      if (url.endsWith("/admin/ollama/standard") && method === "PUT") {
        box.standard = onGemma({ chat_default_label: "Qwen 3 · 4B" });
        return jsonResponse(200, box.standard);
      }
      if (url.includes("/admin/models/default") && method === "PUT") {
        box.standard = onGemma();
        return jsonResponse(200, { default_model_id: "gemma-standard" });
      }
      return null;
    });
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const b = await block();
    await user.click(b.getByRole("button", { name: "Use as the standard model" }));
    expect(
      await b.findByText(
        "New chats, Auto and speakers still use Qwen 3 · 4B, because it is this household's default model.",
      ),
    ).toBeInTheDocument();
    expect(b.getByText("Background work now uses Gemma 4 12B.")).toBeInTheDocument();
    await user.click(b.getByRole("button", { name: "Use Gemma 4 12B there too" }));
    await waitFor(() => expect(b.queryByRole("button", { name: "Use Gemma 4 12B there too" })).toBeNull());
    expect(calls.find((c) => c.url.includes("/admin/models/default"))?.body).toEqual({
      model_id: "gemma-standard",
    });
  });

  it.each([
    [409, "not_installed", "That model isn't downloaded yet. Download it first."],
    [503, "ollama_unreachable", "Lumogis can't reach its local AI right now. Try again in a minute."],
  ])("words a %i in a plain sentence and reads the state again", async (code, detail, sentence) => {
    const box = { standard: standard() };
    const { fetchImpl, calls } = world(box, (url, method) =>
      url.endsWith("/admin/ollama/standard") && method === "PUT" ? jsonResponse(code, { detail }) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const b = await block();
    const reads = calls.filter((c) => c.url.includes("/discovery")).length;
    await user.click(b.getByRole("button", { name: "Use as the standard model" }));
    expect(await b.findByRole("alert")).toHaveTextContent(sentence);
    expect(b.queryByText(/Background work now uses/)).toBeNull();
    await waitFor(() => expect(calls.filter((c) => c.url.includes("/discovery")).length).toBeGreaterThan(reads));
  });

  it("on Gemma offers the way back, with a download first when the small model is missing", async () => {
    const box = { standard: onGemma({ small_installed: false }) };
    const { fetchImpl, calls } = world(box, (url) =>
      url.includes("/pull/async") ? jsonResponse(409, { detail: "ollama pull already in progress" }) : null,
    );
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const b = await block();
    expect(
      b.getByText(
        "Use the small model instead. Its answers will often be wrong, and speakers and multi-step tasks stay off.",
      ),
    ).toBeInTheDocument();
    expect(b.getByText("2 GB download")).toBeInTheDocument();
    expect(b.queryByRole("button", { name: "Use the small model" })).toBeNull();
    await user.click(b.getByRole("button", { name: "Download the small model" }));
    expect(await b.findByRole("alert")).toHaveTextContent("A model is already downloading.");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(calls.find((c) => c.url.includes("/pull/async"))?.body).toEqual({ name: "llama3.2:3b" });
  });

  it("switches back to the small model", async () => {
    const box = { standard: onGemma() };
    const { fetchImpl, calls } = world(box, (url, method) => {
      if (url.endsWith("/admin/ollama/standard") && method === "PUT") {
        box.standard = standard({ source: "admin" });
        return jsonResponse(200, box.standard);
      }
      return null;
    });
    renderInApp(<ModelsView />, fetchImpl);
    const user = userEvent.setup();
    const b = await block();
    await user.click(b.getByRole("button", { name: "Use the small model" }));
    expect(await b.findByText("The standard model is Llama 3.2 · 3B.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ model_id: "llama" });
  });

  it("keeps the small-model line, and offers no button when Ollama does not answer", async () => {
    const box = {
      standard: standard({ notice: "small", source: "first_run", check_reason: "no_card", gemma_installed: null }),
    };
    renderInApp(<ModelsView />, world(box).fetchImpl);
    const b = await block();
    expect(b.getByText("This Lumogis runs on a small AI model.")).toBeInTheDocument();
    expect(b.getByText(/needs an NVIDIA graphics card with at least 8 GB \(12 GB is better\)/)).toBeInTheDocument();
    expect(b.getByText("Lumogis can't reach its local AI right now. Try again in a minute.")).toBeInTheDocument();
    expect(b.queryByRole("button")).toBeNull();
  });
});
