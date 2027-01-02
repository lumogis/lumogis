// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import type { ApiClient } from "../../src/api/client";
import { uploadIngestFile, type UploadDestination } from "../../src/api/ingest";

async function sentForm(destination?: UploadDestination): Promise<FormData> {
  let form: FormData | undefined;
  const client = {
    fetch: async (_path: string, init: RequestInit) => {
      form = init.body as FormData;
      return new Response(JSON.stringify({ status: "queued", file_id: "f", job_id: 1 }));
    },
  } as unknown as ApiClient;
  await uploadIngestFile(client, new File(["x"], "a.txt"), { destination });
  return form!;
}

describe("uploadIngestFile destination (LUM-893)", () => {
  it("sends destination=family for Family", async () => {
    expect((await sentForm("family")).get("destination")).toBe("family");
  });

  it.each(["personal", undefined] as const)("sends no destination field for %s", async (d) => {
    expect((await sentForm(d)).has("destination")).toBe(false);
  });
});
