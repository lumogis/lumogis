// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — Settings → Knowledge graph → "Fine-tuning". Range checks are the server's
// (test_kg_admin_routes.py); these tests prove which settings show, the calls, the
// pair-order guard and that no server description is rendered.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { KgTuningSection } from "../../../src/features/admin/KgTuningSection";
import { jsonResponse } from "../../helpers/jsonResponse";

let client: ApiClient;
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client }) }));

const row = (key: string, value: number, def: number, source: "database" | "default" = "default") => ({
  key,
  value,
  default: def,
  type: Number.isInteger(def) && key !== "entity_quality_lower" ? "int" : "float",
  source,
  description: `SERVER-DESC ${key}`,
});

const ALL = [
  row("entity_quality_lower", 0.35, 0.35),
  row("entity_quality_upper", 0.6, 0.6),
  row("graph_edge_quality_threshold", 0.3, 0.3),
  row("graph_cooccurrence_threshold", 3, 3),
  row("graph_min_mention_count", 2, 2),
  row("graph_max_cooccurrence_pairs", 100, 100),
  row("decay_half_life_relates_to", 365, 365),
  // Kept on the server, not shown (nothing reads them, or the graph service ignores them).
  row("entity_promote_on_mention_count", 3, 3),
  row("decay_half_life_mentions", 30, 30),
  row("decay_half_life_discussed_in", 90, 90),
  row("dedup_cron_hour_utc", 3, 3),
  row("graph_viz_max_nodes", 500, 500),
];

function mount(graphOn: boolean, rows: unknown[] = ALL, write?: () => Response) {
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("/kg/settings")) {
      if (init?.method === "POST" || init?.method === "DELETE") return write ? write() : jsonResponse(200, { status: "ok" });
      return jsonResponse(200, { settings: rows });
    }
    return jsonResponse(404, {});
  });
  client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <KgTuningSection graphOn={graphOn} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const writes = () => fetchImpl.mock.calls.filter(([, i]) => i && (i as RequestInit).method && (i as RequestInit).method !== "GET");
  return { fetchImpl, writes };
}

const labels = () => screen.getAllByRole("spinbutton").map((e) => (e as HTMLInputElement).id);

describe("KgTuningSection (LUM-960)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("graph off: only the two quality settings, plus the 'more settings' line", async () => {
    mount(false);
    await screen.findByLabelText("Drop new entries scoring below");
    expect(labels()).toEqual(["kg-setting-entity_quality_lower", "kg-setting-entity_quality_upper"]);
    expect(screen.getByText("More settings appear when the knowledge graph is on.")).toBeInTheDocument();
  });

  it("graph on: the seven settings in table order, and not the ones nothing honours", async () => {
    mount(true);
    await screen.findByLabelText("Drop new entries scoring below");
    expect(labels()).toEqual([
      "kg-setting-entity_quality_lower",
      "kg-setting-entity_quality_upper",
      "kg-setting-graph_edge_quality_threshold",
      "kg-setting-graph_cooccurrence_threshold",
      "kg-setting-graph_min_mention_count",
      "kg-setting-graph_max_cooccurrence_pairs",
      "kg-setting-decay_half_life_relates_to",
    ]);
    expect(screen.queryByText("More settings appear when the knowledge graph is on.")).toBeNull();
    expect(screen.getByText("Changes apply within 30 seconds.")).toBeInTheDocument();
  });

  it("renders no server description", async () => {
    mount(true);
    await screen.findByLabelText("Drop new entries scoring below");
    expect(document.body.textContent).not.toMatch(/SERVER-DESC/);
  });

  it("Save is disabled until the value changes, then posts the string value", async () => {
    const { writes } = mount(true);
    const input = await screen.findByLabelText("Hide links weaker than");
    const save = input.closest("li")!.querySelector("button")!;
    expect(save).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, "0.4");
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() => expect(writes()).toHaveLength(1));
    const [, init] = writes()[0]!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      settings: [{ key: "graph_edge_quality_threshold", value: "0.4" }],
    });
  });

  it("'Back to default' shows only for a stored value and sends DELETE", async () => {
    const rows = ALL.map((r) => (r.key === "graph_min_mention_count" ? { ...r, value: 5, source: "database" } : r));
    const { writes } = mount(true, rows);
    await screen.findByLabelText("Drop new entries scoring below");
    const buttons = screen.getAllByRole("button", { name: "Back to default" });
    expect(buttons).toHaveLength(1);
    await userEvent.click(buttons[0]!);
    await waitFor(() => expect(writes()).toHaveLength(1));
    const [url, init] = writes()[0]!;
    expect(String(url)).toContain("/kg/settings/graph_min_mention_count");
    expect((init as RequestInit).method).toBe("DELETE");
  });

  it("a lower value at or above the upper one disables Save, explains, and sends nothing", async () => {
    const { writes } = mount(false);
    const lower = await screen.findByLabelText("Drop new entries scoring below");
    await userEvent.clear(lower);
    await userEvent.type(lower, "0.7");
    expect(screen.getByText("The first number must be lower than the second.")).toBeInTheDocument();
    expect(lower.closest("li")!.querySelector("button")).toBeDisabled();
    expect(writes()).toHaveLength(0);
  });

  it("an upper value at or below the lower one is refused the same way", async () => {
    mount(false);
    const upper = await screen.findByLabelText("Ask about new entries scoring below");
    await userEvent.clear(upper);
    await userEvent.type(upper, "0.2");
    expect(screen.getByText("The first number must be lower than the second.")).toBeInTheDocument();
    expect(upper.closest("li")!.querySelector("button")).toBeDisabled();
  });

  it("a 400 from the server shows an error alert, not its text", async () => {
    mount(true, ALL, () => jsonResponse(400, { detail: "SERVER-BAD value out of range" }));
    const input = await screen.findByLabelText("Most links written per document");
    await userEvent.clear(input);
    await userEvent.type(input, "50");
    await userEvent.click(input.closest("li")!.querySelector("button")!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Lumogis couldn't save that setting.");
    expect(document.body.textContent).not.toMatch(/SERVER-BAD/);
  });
});
