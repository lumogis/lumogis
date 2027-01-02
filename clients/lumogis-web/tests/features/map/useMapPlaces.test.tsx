// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { StrictMode, useMemo, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { getKnowledgeMap, MAP_QUERY_KEY, type KnowledgeMapResponse } from "../../../src/api/knowledgeMap";
import { buildModel } from "../../../src/features/map/mapModel";
import { useMapPlaces } from "../../../src/features/map/useMapPlaces";
import { answer } from "./mapFixtures";
import { mapClient } from "./mapSupport";

const settle = () => act(() => new Promise<void>((r) => setTimeout(r, 30)));

function mount(body: KnowledgeMapResponse | (() => KnowledgeMapResponse), { putStatus = 204, queryClient = new QueryClient() } = {}) {
  const { client, puts } = mapClient(typeof body === "function" ? body : () => body, putStatus);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <StrictMode>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </StrictMode>
  );
  const seen: Array<number | null> = [];
  const view = renderHook(
    () => {
      const q = useQuery({ queryKey: MAP_QUERY_KEY, queryFn: () => getKnowledgeMap(client), staleTime: Infinity });
      const model = useMemo(() => (q.data ? buildModel(q.data) : null), [q.data]);
      const result = useMapPlaces(model, client);
      seen.push(result.places?.length ?? null);
      return result;
    },
    { wrapper },
  );
  return { ...view, puts, queryClient, client, seen };
}

const entries = (placed: number, fresh: number) => [
  ...Array.from({ length: placed }, (_, i) => ({ id: `old${i}`, x: i * 300, y: 0 })),
  ...Array.from({ length: fresh }, (_, i) => ({ id: `new${i}` })),
];
const together = (list: Array<{ id: string }>) => list.map((e) => [e.id, list[0]!.id].filter((v, i, a) => a.indexOf(v) === i));
const body = (placed: number, fresh: number) => answer(entries(placed, fresh), together(entries(placed, fresh)));

describe("useMapPlaces", () => {
  it("arranges everything when nothing has a place, and saves once without replace", async () => {
    const view = mount(body(0, 4));
    await waitFor(() => expect(view.puts).toHaveLength(1));
    await settle();
    expect(view.puts).toHaveLength(1);
    expect(view.puts[0]!.replace).toBe(false);
    expect(view.puts[0]!.places).toHaveLength(4);
    expect(view.result.current.places).toHaveLength(4);
    expect(view.result.current.grownALot).toBe(false);
  });

  it("leaves 3 placed entries where they are, saves the 20 new ones and offers to arrange again", async () => {
    const view = mount(body(3, 20));
    await waitFor(() => expect(view.puts).toHaveLength(1));
    expect(view.result.current.places!.slice(0, 3)).toEqual([
      { x: 0, y: 0 },
      { x: 300, y: 0 },
      { x: 600, y: 0 },
    ]);
    expect(view.puts[0]!.places.map((p) => p.id)).toEqual(Array.from({ length: 20 }, (_, i) => `new${i}`));
    expect(view.result.current.grownALot).toBe(true);
    act(() => view.result.current.dismissGrown());
    expect(view.result.current.grownALot).toBe(false);
  });

  it("saves only a few new ones without an offer", async () => {
    const view = mount(body(5, 2));
    await waitFor(() => expect(view.puts).toHaveLength(1));
    expect(view.puts[0]!.places).toHaveLength(2);
    expect(view.result.current.grownALot).toBe(false);
  });

  it("saves with replace only for Arrange again", async () => {
    const view = mount(body(3, 0));
    await waitFor(() => expect(view.result.current.places).not.toBeNull());
    await settle();
    expect(view.puts).toHaveLength(0);
    act(() => view.result.current.arrangeAgain());
    await waitFor(() => expect(view.puts).toHaveLength(1));
    expect(view.puts[0]!.replace).toBe(true);
    expect(view.puts[0]!.places).toHaveLength(3);
    expect(view.result.current.arrangement).toBe(1);
  });

  it("writes saved places into the cached answer, so a second visit sends nothing", async () => {
    const first = mount(body(0, 3));
    await waitFor(() => expect(first.puts).toHaveLength(1));
    await waitFor(() =>
      expect(first.queryClient.getQueryData<KnowledgeMapResponse>(MAP_QUERY_KEY)!.entries[0]!.x).not.toBeNull(),
    );
    const places = first.result.current.places;
    first.unmount();
    const second = mount(body(0, 3), { queryClient: first.queryClient });
    await waitFor(() => expect(second.result.current.places).toEqual(places));
    await settle();
    expect(second.puts).toHaveLength(0);
  });

  it("keeps the picture and says nothing when saving fails", async () => {
    const view = mount(body(0, 3), { putStatus: 503 });
    await waitFor(() => expect(view.puts).toHaveLength(1));
    await settle();
    expect(view.result.current.places).toHaveLength(3);
    expect(view.queryClient.getQueryData<KnowledgeMapResponse>(MAP_QUERY_KEY)!.entries[0]!.x).toBeNull();
  });

  // StrictMode runs an effect twice only when the page mounts, so only a model that is there
  // at once (the answer still cached) can be placed twice. `mount` renders in StrictMode.
  it("saves once when the answer is already there at mount, as on a return to the page", async () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(MAP_QUERY_KEY, body(3, 2));
    const view = mount(body(3, 2), { queryClient });
    await waitFor(() => expect(view.puts.length).toBeGreaterThan(0));
    await settle();
    expect(view.puts).toHaveLength(1);
  });

  it.each([503, 204])("keeps what is on screen where it is through a refetch (save answers %i)", async (putStatus) => {
    let current = body(0, 3);
    const view = mount(() => current, { putStatus });
    await waitFor(() => expect(view.puts).toHaveLength(1));
    await settle();
    const before = view.result.current.places!;
    // The server still knows no place, and one entry is new.
    current = body(0, 4);
    await act(() => view.queryClient.refetchQueries({ queryKey: MAP_QUERY_KEY }));
    await waitFor(() => expect(view.result.current.places).toHaveLength(4));
    await settle();
    expect(view.result.current.places!.slice(0, 3)).toEqual(before);
    expect(view.puts).toHaveLength(2);
    expect(view.puts[1]!.places.map((p) => p.id)).toEqual(["new3"]);
    expect(view.result.current.grownALot).toBe(false);
  });

  it("has places for a new entry at once, without a gap in between", async () => {
    let current = body(3, 0);
    const view = mount(() => current);
    await waitFor(() => expect(view.result.current.places).not.toBeNull());
    current = body(3, 1);
    await act(() => view.queryClient.refetchQueries({ queryKey: MAP_QUERY_KEY }));
    await waitFor(() => expect(view.result.current.places).toHaveLength(4));
    expect(view.seen.slice(view.seen.indexOf(3))).not.toContain(null);
  });

  it("saves nothing when the page is left during the first arrangement", async () => {
    let time = 0;
    // Every look at the clock is a slice later, so the arrangement waits between its steps.
    const clock = vi.spyOn(performance, "now").mockImplementation(() => (time += 100));
    try {
      const view = mount(body(0, 40));
      await waitFor(() => expect(clock.mock.calls.length).toBeGreaterThan(5));
      expect(view.result.current.places).toBeNull();
      view.unmount();
      await act(() => new Promise<void>((r) => setTimeout(r, 300)));
      expect(view.puts).toHaveLength(0);
    } finally {
      clock.mockRestore();
    }
  });
});
