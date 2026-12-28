// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The Data check CSV download helper (LUM-1058): the path it asks for and what it reads
// back from the two `X-Lumogis-Export-*` headers. The file's contents are server-computed
// and proved by the pytest suite.

import { describe, expect, it, vi } from "vitest";

import { downloadIntegrityExport, integrityExportPath } from "../../src/api/adminIntegrity";
import { ApiError, ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import { downloadBlob } from "../../src/lib/downloadBlob";

vi.mock("../../src/lib/downloadBlob", () => ({ downloadBlob: vi.fn() }));

function clientFor(res: Response): ApiClient {
  const fetchImpl = (async () => res) as typeof fetch;
  return new ApiClient({ tokens: new AccessTokenStore(), fetchImpl });
}

describe("integrityExportPath", () => {
  it("asks for the open findings by default", () => {
    expect(integrityExportPath({ kind: null })).toBe("/api/v1/admin/integrity/findings.csv?status=open");
  });
  it("adds the kind", () => {
    expect(integrityExportPath({ kind: "file_missing" })).toContain("kind=file_missing");
  });
});

describe("downloadIntegrityExport", () => {
  it("reads the row count and a missing truncation header as null", async () => {
    const res = new Response("x", { status: 200, headers: { "X-Lumogis-Export-Rows": "7" } });
    const out = await downloadIntegrityExport(clientFor(res), {}, new Date(2026, 11, 3));
    expect(out).toEqual({ rows: 7, truncatedAt: null });
    expect(vi.mocked(downloadBlob).mock.calls.at(-1)![1]).toBe("lumogis-data-check-2026-12-03.csv");
  });

  it("reads the truncation header and puts it in the file name", async () => {
    const res = new Response("x", {
      status: 200,
      headers: { "X-Lumogis-Export-Rows": "10000", "X-Lumogis-Export-Truncated": "10000" },
    });
    const out = await downloadIntegrityExport(clientFor(res), {}, new Date(2026, 0, 9));
    expect(out).toEqual({ rows: 10000, truncatedAt: 10000 });
    expect(vi.mocked(downloadBlob).mock.calls.at(-1)![1]).toBe("lumogis-data-check-2026-01-09-newest-10000.csv");
  });

  it("throws an ApiError when the server refuses, and saves nothing", async () => {
    vi.mocked(downloadBlob).mockClear();
    const res = new Response(JSON.stringify({ error: "audit_unavailable" }), { status: 503 });
    await expect(downloadIntegrityExport(clientFor(res))).rejects.toBeInstanceOf(ApiError);
    expect(downloadBlob).not.toHaveBeenCalled();
  });
});
