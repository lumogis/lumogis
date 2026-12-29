// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Download original (LUM-930): the client call and the hook, against a fake client.

import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, type ApiClient } from "../../src/api/client";
import { downloadOriginal } from "../../src/api/documents";
import { useDownloadOriginal } from "../../src/features/documents/useDocuments";
import { downloadBlob } from "../../src/lib/downloadBlob";

vi.mock("../../src/lib/downloadBlob", () => ({ downloadBlob: vi.fn() }));

/** `ApiClient.fetch` resolves with any status and rejects only when nothing answered. */
function fakeClient(answer: () => Promise<Response>) {
  const fetch = vi.fn((_path: string) => answer());
  return { fetch, client: { fetch } as unknown as ApiClient };
}

const file = (headers: Record<string, string> = {}) =>
  Promise.resolve(new Response("bytes", { status: 200, headers }));

const refusal = (status: number, error: string) => () =>
  Promise.resolve(new Response(JSON.stringify({ detail: { error } }), { status }));

describe("downloadOriginal", () => {
  beforeEach(() => vi.mocked(downloadBlob).mockReset());

  it("saves the file under the name in the answer", async () => {
    const { client, fetch } = fakeClient(() =>
      file({ "Content-Disposition": "attachment; filename*=utf-8''Mietvertrag%20K%C3%B6ln.pdf" }),
    );

    await downloadOriginal(client, 5, "shown.pdf");

    expect(fetch).toHaveBeenCalledWith("/api/v1/documents/5/download");
    expect(downloadBlob).toHaveBeenCalledWith(expect.anything(), "Mietvertrag Köln.pdf");
  });

  it("uses the shown name when the answer names none", async () => {
    await downloadOriginal(fakeClient(() => file()).client, 5, "shown.pdf");

    expect(downloadBlob).toHaveBeenCalledWith(expect.anything(), "shown.pdf");
  });

  it("saves nothing when the answer is a refusal", async () => {
    const { client } = fakeClient(refusal(404, "source_unavailable"));

    await expect(downloadOriginal(client, 5, "shown.pdf")).rejects.toBeInstanceOf(ApiError);
    expect(downloadBlob).not.toHaveBeenCalled();
  });
});

describe("useDownloadOriginal", () => {
  async function failWith(answer: () => Promise<Response>) {
    const qc = new QueryClient();
    qc.setQueryData(["documents", 5], { document_id: 5 });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: qc }, children);
    const { result } = renderHook(() => useDownloadOriginal(fakeClient(answer).client), {
      wrapper,
    });
    act(() => result.current.mutate({ documentId: 5, fallbackName: "a.pdf" }));
    await waitFor(() => expect(result.current.isError).toBe(true));
    return qc.getQueryState(["documents", 5])?.isInvalidated;
  }

  it("reads the document again after a 404", async () => {
    expect(await failWith(refusal(404, "source_unavailable"))).toBe(true);
  });

  it.each([
    ["a server error", refusal(500, "boom")],
    ["a lost connection", () => Promise.reject(new TypeError("Failed to fetch"))],
  ])("keeps the page as it is after %s", async (_name, answer) => {
    expect(await failWith(answer)).toBe(false);
  });
});
