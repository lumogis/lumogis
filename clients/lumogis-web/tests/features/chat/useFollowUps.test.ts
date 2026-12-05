// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — `useFollowUps` (LUM-1041): one in-flight request, replace-on-request,
// every failure shows nothing.

import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { useFollowUps } from "../../../src/features/chat/useFollowUps";

function okJson(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

/** A fetch whose calls stay pending until the test resolves them, honouring abort. */
function pendingFetch() {
  const calls: { init: RequestInit; resolve(r: Response): void; reject(e: unknown): void }[] = [];
  const fetchImpl = vi.fn(
    (_url: string, init: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        init.signal?.addEventListener("abort", () =>
          reject(new DOMException("aborted", "AbortError")),
        );
        calls.push({ init, resolve, reject });
      }),
  );
  return { fetchImpl, calls };
}

function makeClient(fetchImpl: unknown): ApiClient {
  return new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as typeof fetch });
}

const ARGS = { rowId: "a1", model: "llama", question: "q", answer: "a" };

afterEach(() => vi.restoreAllMocks());

describe("useFollowUps", () => {
  it("makes no request when disabled", () => {
    const fetchImpl = vi.fn();
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: false }));
    act(() => result.current.request(ARGS));
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("keeps its callbacks' identity across re-renders", () => {
    const client = makeClient(vi.fn());
    const { result, rerender } = renderHook(() => useFollowUps({ client, enabled: true }));
    const first = result.current;
    rerender();
    expect(result.current.request).toBe(first.request);
    expect(result.current.cancel).toBe(first.cancel);
    expect(result.current.clear).toBe(first.clear);
    expect(result.current.suggestionsFor).toBe(first.suggestionsFor);
  });

  it("a resolved list is shown for its row only", async () => {
    const fetchImpl = vi.fn(async () => okJson({ suggestions: ["Why?", "How?"], skipped: null }));
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(result.current.suggestionsFor("a1")).toEqual(["Why?", "How?"]));
    expect(result.current.suggestionsFor("other")).toBeNull();
  });

  it("an empty list keeps nothing", async () => {
    const fetchImpl = vi.fn(async () => okJson({ suggestions: [], skipped: "rate_limited" }));
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    await act(async () => {});
    expect(result.current.suggestionsFor("a1")).toBeNull();
  });

  it.each([
    ["a 500", async () => new Response("boom", { status: 500 })],
    [
      "a network failure",
      async () => {
        throw new TypeError("Failed to fetch");
      },
    ],
  ])("%s shows nothing, throws nothing and logs nothing", async (_name, impl) => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const fetchImpl = vi.fn(impl);
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    await act(async () => {});
    expect(result.current.suggestionsFor("a1")).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });

  it("a second request aborts the first; only the second result is kept", async () => {
    const { fetchImpl, calls } = pendingFetch();
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(calls).toHaveLength(1));
    act(() => result.current.request({ ...ARGS, rowId: "a2" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0].init.signal?.aborted).toBe(true);
    await act(async () => calls[1].resolve(okJson({ suggestions: ["Second?"], skipped: null })));
    await waitFor(() => expect(result.current.suggestionsFor("a2")).toEqual(["Second?"]));
    expect(result.current.suggestionsFor("a1")).toBeNull();
  });

  it("cancel() aborts in flight but keeps shown items; clear() empties", async () => {
    const { fetchImpl, calls } = pendingFetch();
    const { result } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => calls[0].resolve(okJson({ suggestions: ["Shown?"], skipped: null })));
    await waitFor(() => expect(result.current.suggestionsFor("a1")).toEqual(["Shown?"]));
    act(() => result.current.request({ ...ARGS, rowId: "a2" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    act(() => result.current.cancel());
    expect(calls[1].init.signal?.aborted).toBe(true);
    expect(result.current.suggestionsFor("a1")).toEqual(["Shown?"]);
    act(() => result.current.clear());
    expect(result.current.suggestionsFor("a1")).toBeNull();
  });

  it("turning enabled off clears and aborts", async () => {
    const { fetchImpl, calls } = pendingFetch();
    const client = makeClient(fetchImpl);
    const { result, rerender } = renderHook(({ on }) => useFollowUps({ client, enabled: on }), {
      initialProps: { on: true },
    });
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(calls).toHaveLength(1));
    rerender({ on: false });
    expect(calls[0].init.signal?.aborted).toBe(true);
    expect(result.current.suggestionsFor("a1")).toBeNull();
  });

  it("unmount aborts", async () => {
    const { fetchImpl, calls } = pendingFetch();
    const { result, unmount } = renderHook(() => useFollowUps({ client: makeClient(fetchImpl), enabled: true }));
    act(() => result.current.request(ARGS));
    await waitFor(() => expect(calls).toHaveLength(1));
    unmount();
    expect(calls[0].init.signal?.aborted).toBe(true);
  });
});
