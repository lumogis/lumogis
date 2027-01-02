// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models: the models on this computer (LUM-1061). Takes over the
// Ollama cases that lived in AdminSystemStatusView.test.tsx (LUM-423): pull with
// progress, 409, delete confirmation, discovery error. Fit, sizes and the default
// rule are computed on the server (pytest); this checks what the page does with them.

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { LocalModelsBlock } from "../../../src/features/models/LocalModelsBlock";
import { useModelPull } from "../../../src/features/models/useModelPull";
import { jsonResponse } from "../../helpers/jsonResponse";
import { discovery, makeWorld, renderInApp } from "./modelsFixtures";

afterEach(() => cleanup());

/** The block with the page's download state, as ModelsView gives it. */
function AdminBlock(): JSX.Element {
  return <LocalModelsBlock isAdmin pull={useModelPull()} />;
}

const JOB = "550e8400-e29b-41d4-a716-446655440000";

function job(status: "running" | "succeeded" | "failed", over: Record<string, unknown> = {}) {
  return {
    job_id: JOB,
    model_name: "gemma3:4b",
    status,
    progress_pct: status === "running" ? 40 : status === "succeeded" ? 100 : null,
    status_message: status === "running" ? "downloading" : null,
    error_message: status === "failed" ? "pull failed" : null,
    qdrant_init_warning: null,
    created_at: null,
    started_at: null,
    finished_at: null,
    ...over,
  };
}

describe("LocalModelsBlock (admin)", () => {
  it("lists each model with its friendly name, size, memory and fit badge; no search model", async () => {
    const { fetchImpl } = makeWorld("admin");
    renderInApp(<AdminBlock />, fetchImpl);
    const list = await screen.findByRole("list", { name: "Models on this computer" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Llama 3.2 · 3B");
    expect(rows[0]).toHaveTextContent("2.0 GB on disk");
    expect(rows[0]).toHaveTextContent("Needs about 3.1 GB of memory");
    expect(within(rows[0]).getByText("Fits")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Too big for this computer")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Tight")).toBeInTheDocument();
    expect(list).not.toHaveTextContent(/nomic|embed/i);
    expect(within(list).getByRole("button", { name: "Remove Llama 3.2 · 3B" })).toBeInTheDocument();
  });

  it("shows no badge when the server sent no fit (memory unknown)", async () => {
    const d = discovery();
    const local = d.local.map((m) => ({ ...m, fit: undefined }));
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/ollama/discovery") ? jsonResponse(200, { ...d, local, suggestions: [], machine_memory_bytes: undefined }) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    const list = await screen.findByRole("list", { name: "Models on this computer" });
    expect(list).not.toHaveTextContent(/Fits|Tight|Too big/);
  });

  it("offers the four suggestions, installed ones without a Download button, and Other model", async () => {
    const { fetchImpl, calls } = makeWorld("admin");
    renderInApp(<AdminBlock />, fetchImpl);
    const add = await screen.findByRole("list", { name: "Models you can add" });
    const rows = await within(add).findAllByRole("listitem");
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent("On this computer");
    expect(within(rows[0]).queryByRole("button")).toBeNull();
    const user = userEvent.setup();
    await user.click(within(rows[2]).getByRole("button", { name: "Download Gemma 3 · 4B" }));
    await waitFor(() =>
      expect(calls.find((c) => c.url.includes("/pull/async"))?.body).toEqual({ name: "gemma3:4b" }),
    );
    expect(screen.getByLabelText("Other model")).toBeInTheDocument();
  });

  it("downloads a model typed by name, and shows progress while it runs", async () => {
    let polls = 0;
    const { fetchImpl, calls } = makeWorld("admin", (u) => {
      if (u.includes("/pull/async")) return jsonResponse(202, { status: "started", job_id: JOB });
      if (u.includes(`/pull/jobs/${JOB}`)) return jsonResponse(200, polls++ < 50 ? job("running") : job("succeeded"));
      return null;
    });
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Other model"), "mistral:7b");
    const area = screen.getByLabelText("Other model").closest("div")!.parentElement!;
    await user.click(within(area).getByRole("button", { name: "Download" }));
    await waitFor(() => expect(calls.find((c) => c.url.includes("/pull/async"))?.body).toEqual({ name: "mistral:7b" }));
    expect(await screen.findByRole("progressbar", { name: "Local AI download progress" })).toBeInTheDocument();
  });

  it("shows the search-index warning a finished download reports", async () => {
    const { fetchImpl } = makeWorld("admin", (u) => {
      if (u.includes("/pull/async")) return jsonResponse(202, { status: "started", job_id: JOB });
      if (u.includes(`/pull/jobs/${JOB}`)) return jsonResponse(200, job("succeeded", { qdrant_init_warning: "Search index rebuilt." }));
      return null;
    });
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Download Gemma 3 · 4B" }));
    expect(await screen.findByText("Search index rebuilt.")).toBeInTheDocument();
  });

  it("says so when a download is already running (409)", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/pull/async") ? jsonResponse(409, { detail: "ollama pull already in progress" }) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Download Gemma 3 · 4B" }));
    expect(await screen.findByText(/already downloading/)).toBeInTheDocument();
  });

  it("resumes the progress of a download already running when the page opens", async () => {
    const { fetchImpl } = makeWorld("admin", (u) => {
      if (u.includes("/pull/jobs/active")) return jsonResponse(200, { job: job("running") });
      if (u.includes(`/pull/jobs/${JOB}`)) return jsonResponse(200, job("running"));
      return null;
    });
    renderInApp(<AdminBlock />, fetchImpl);
    expect(await screen.findByText(/Downloading gemma3:4b/)).toBeInTheDocument();
  });

  it("removes a model only after the confirmation, and says when it is the household default", async () => {
    const { fetchImpl, calls } = makeWorld("admin", (u) =>
      u.includes("/ollama/delete") ? jsonResponse(200, { status: "deleted", name: "llama3.2:3b" }) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove Llama 3.2 · 3B" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("New chats will then start with another model.");
    expect(calls.some((c) => c.url.includes("/ollama/delete"))).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Remove model" }));
    await waitFor(() => expect(calls.find((c) => c.url.includes("/ollama/delete"))?.body).toEqual({ name: "llama3.2:3b" }));
  });

  it("a model that is not the default gets no default sentence, and Cancel sends nothing", async () => {
    const { fetchImpl, calls } = makeWorld("admin");
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove Qwen 3 · 4B" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).not.toHaveTextContent("New chats will then start");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(calls.some((c) => c.url.includes("/ollama/delete"))).toBe(false);
  });

  it("the standard model has no Remove button and says why", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/ollama/discovery")
        ? jsonResponse(200, discovery({ standard: { model_id: "llama", label: "Llama 3.2 · 3B" } }))
        : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    const list = await screen.findByRole("list", { name: "Models on this computer" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("This is the standard model. To remove it, stop using it as the standard model first.");
    expect(within(rows[0]).queryByRole("button")).toBeNull();
    expect(within(rows[1]).getByRole("button", { name: "Remove Llama 3.1 · 8B" })).toBeInTheDocument();
  });

  it("without a standard model no download counts as the standard", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/ollama/discovery") ? jsonResponse(200, discovery({ standard: { notice: "none" } })) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    // Neither has a name in alias_map.
    expect(await screen.findByRole("button", { name: "Remove Llama 3.1 · 8B" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove Qwen 3 · 4B" })).toBeInTheDocument();
    expect(screen.queryByText(/This is the standard model/)).toBeNull();
  });

  it("says why when the server refuses to remove the standard model (409)", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/ollama/delete") ? jsonResponse(409, { detail: "standard_model" }) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove Llama 3.2 · 3B" }));
    await user.click(await screen.findByRole("button", { name: "Remove model" }));
    expect(await screen.findByText(/This is the standard model\. To remove it/)).toBeInTheDocument();
  });

  it("shows an error when the models cannot be listed", async () => {
    const { fetchImpl } = makeWorld("admin", (u) =>
      u.includes("/ollama/discovery") ? jsonResponse(503, { detail: "down" }) : null,
    );
    renderInApp(<AdminBlock />, fetchImpl);
    expect(await screen.findByText(/couldn't list the local AI models/)).toBeInTheDocument();
  });
});

describe("LocalModelsBlock (member)", () => {
  it("lists the local models the member can use, by name, with no sizes, badges or buttons", async () => {
    const { fetchImpl, calls } = makeWorld("user");
    renderInApp(<LocalModelsBlock isAdmin={false} />, fetchImpl);
    expect(await screen.findByText("Llama 3.2 · 3B")).toBeInTheDocument();
    expect(screen.getByText("Your household admin adds and removes models.")).toBeInTheDocument();
    expect(screen.queryByText(/GB|Fits|Tight/)).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(calls.some((c) => c.url.includes("/admin/"))).toBe(false);
  });
});

describe("LocalModelsBlock (admin), nothing to list (LUM-1224)", () => {
  const empty = (gemmaInstalled: boolean | null) =>
    makeWorld("admin", (u) =>
      u.includes("/ollama/discovery")
        ? jsonResponse(200, discovery({
            local: [],
            standard: {
              source: "existing", reason: "existing", check_reason: "no_card", card_too_small: false,
              ...(gemmaInstalled === null ? {} : { gemma_installed: gemmaInstalled }),
            },
          }))
        : null,
    );

  it("says there are no chat models when Ollama answers", async () => {
    renderInApp(<AdminBlock />, empty(false).fetchImpl);
    expect(await screen.findByText("No chat models on this computer.")).toBeInTheDocument();
    expect(screen.queryByText(/may not be running/)).toBeNull();
  });

  it("says the local AI may not be running when Ollama does not answer", async () => {
    renderInApp(<AdminBlock />, empty(null).fetchImpl);
    expect(await screen.findByText(/may not be running/)).toBeInTheDocument();
  });
});
