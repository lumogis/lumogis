// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../src/api/client";
import {
  MEMBER_INSTRUCTIONS_QUERY_KEY,
  charCount,
  fetchMemberInstructions,
  putMemberInstructions,
} from "../../src/api/memberInstructions";
import { AccessTokenStore } from "../../src/api/tokens";
import { jsonResponse } from "../helpers/jsonResponse";

const BODY = {
  about_you: "a",
  answer_style: "b",
  enabled: true,
  active: true,
  limits: { about_you: 1000, answer_style: 1000 },
  updated_at: null,
};

function clientWith(fetchImpl: typeof fetch): ApiClient {
  return new ApiClient({ tokens: new AccessTokenStore(), fetchImpl });
}

describe("memberInstructions api", () => {
  it("GETs and PUTs /api/v1/me/instructions with all three fields", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const fetchImpl = vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      calls.push({ url: String(input), method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
      return jsonResponse(200, BODY);
    }) as unknown as typeof fetch;
    const client = clientWith(fetchImpl);

    expect(await fetchMemberInstructions(client)).toEqual(BODY);
    await putMemberInstructions(client, { about_you: "a", answer_style: "b", enabled: false });

    expect(calls[0]).toMatchObject({ method: "GET" });
    expect(calls[0]!.url).toContain("/api/v1/me/instructions");
    expect(calls[1]).toMatchObject({
      method: "PUT",
      body: { about_you: "a", answer_style: "b", enabled: false },
    });
  });

  it("shares one query key between the page and the chat hint", () => {
    expect(MEMBER_INSTRUCTIONS_QUERY_KEY).toEqual(["me", "instructions"]);
  });

  it("counts code points, as the server does (1,000 emoji are 1,000)", () => {
    expect(charCount("abc")).toBe(3);
    expect(charCount("😀".repeat(1000))).toBe(1000);
    expect("😀".repeat(1000).length).toBe(2000); // what a maxLength attribute would count
    expect(charCount("")).toBe(0);
  });
});
