// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { afterEach, describe, expect, it, vi } from "vitest";

import { connect, disconnect, parseCode } from "../../extension/src/connection";
import { COPY } from "../../extension/src/copy";
import { HomeError, homeFor } from "../../extension/src/home";
import { codeFor, fakeChrome, KEY } from "./fakeChrome";
import { fields } from "./fakeSite";

const good = codeFor({ a: "http://192.168.1.20:8080", k: KEY });

afterEach(() => vi.unstubAllGlobals());

describe("the connection code", () => {
  it("holds the address and the key", () => {
    expect(parseCode(`  ${good}\n`)).toEqual({ origin: "http://192.168.1.20:8080", key: KEY });
  });

  it.each([
    good.replace("lumogis1.", "lumogis2."),
    "lumogis1.***",
    "lumogis1.bm90IGpzb24",
    codeFor(null),
    codeFor({ a: "http://home.test/api", k: KEY }),
    codeFor({ a: "http://home.test/?x=1", k: KEY }),
    codeFor({ a: "http://user@home.test", k: KEY }),
    codeFor({ a: "file:///etc", k: KEY }),
    codeFor({ a: "javascript:alert(1)", k: KEY }),
    codeFor({ a: "http://home.test", k: "lmcp_short" }),
    codeFor({ a: "http://home.test", k: 5 }),
  ])("refuses %s with a sentence", (code) => expect(() => parseCode(code)).toThrow(COPY.badCode));
});

describe("connect", () => {
  it("asks Chrome for the home before anything is awaited, and stores after home answers", async () => {
    const { calls } = fakeChrome();
    const status = vi.fn(async () => calls.push("status"));
    const done = connect(good, status);
    expect(calls).toEqual(["ask http://192.168.1.20/*"]);
    await done;
    expect(calls).toEqual(["ask http://192.168.1.20/*", "status", "store connection"]);
  });

  it("stores nothing when Chrome says no", async () => {
    const { calls, local } = fakeChrome({ grant: false });
    const status = vi.fn();
    await expect(connect(good, status)).rejects.toThrow(COPY.needsPermission);
    expect(status).not.toHaveBeenCalled();
    expect(local).toEqual({});
    expect(calls).toHaveLength(1);
  });

  it("stores nothing when home doesn't answer", async () => {
    const { local } = fakeChrome();
    await expect(connect(good, () => Promise.reject(new HomeError("unreachable")))).rejects.toThrow("unreachable");
    expect(local).toEqual({});
  });

  it("gives the permission back when the new address doesn't answer", async () => {
    const { calls } = fakeChrome();
    await expect(connect(good, () => Promise.reject(new HomeError("unreachable")))).rejects.toThrow("unreachable");
    expect(calls).toEqual(["ask http://192.168.1.20/*", "give back http://192.168.1.20/*"]);
  });

  it("keeps a permission it already had", async () => {
    const { calls } = fakeChrome({ origins: ["http://192.168.1.20/*"] });
    await expect(connect(good, () => Promise.reject(new HomeError("unreachable")))).rejects.toThrow("unreachable");
    expect(calls).toEqual(["ask http://192.168.1.20/*"]);
  });

  it("gives the permission back on disconnect", async () => {
    const { calls, local } = fakeChrome({ local: { connection: parseCode(good) } });
    await disconnect();
    expect(local).toEqual({});
    expect(calls).toEqual(["give back http://192.168.1.20/*"]);
  });
});

describe("the calls home", () => {
  const answer = (status: number, body?: unknown, headers?: Record<string, string>) =>
    vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status, headers }));
  const home = (fetchImpl: typeof fetch) => homeFor({ origin: "http://home.test", key: KEY }, fetchImpl);
  const signal = new AbortController().signal;

  it("send the key, no cookies, and follow no redirect", async () => {
    const fetchImpl = answer(200, fields());
    await home(fetchImpl).readOffer({ wish: "w", title: "t", text: "x" }, signal);
    const [address, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(address).toBe("http://home.test/api/v1/browser/read-offer");
    expect(init).toMatchObject({ method: "POST", credentials: "omit", redirect: "error", cache: "no-store" });
    expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${KEY}`);
  });

  it.each([
    [401, { error: "x" }, "disconnected"],
    [403, { error: "x" }, "unreachable"],
    [409, { detail: { code: "no_home_model" } }, "no_home_model"],
    [422, { detail: [] }, "model_error"],
    [502, { detail: { code: "model_error" } }, "model_error"],
    [502, undefined, "unreachable"],
    [503, { detail: { code: "model_unavailable" } }, "model_unavailable"],
    [500, undefined, "unreachable"],
  ])("turn status %i into its code", async (status, body, code) => {
    await expect(home(answer(status, body)).status()).rejects.toMatchObject({ code });
  });

  it("carry Retry-After", async () => {
    await expect(home(answer(429, {}, { "Retry-After": "17" })).status()).rejects.toMatchObject({ code: "rate_limited", retryAfter: 17 });
  });

  it("wait 15 seconds for the status and longer than Core's 300 for an offer", async () => {
    const limit = vi.spyOn(AbortSignal, "timeout");
    await home(answer(200, { api: 1 })).status();
    await home(answer(200, fields())).readOffer({ wish: "w", title: "t", text: "x" }, signal);
    expect(limit.mock.calls).toEqual([[15_000], [330_000]]);
    limit.mockRestore();
  });

  it("say unreachable when nothing answers", async () => {
    const down = vi.fn(async () => Promise.reject(new TypeError("Failed to fetch")));
    await expect(home(down).status()).rejects.toMatchObject({ code: "unreachable" });
  });

  it("don't trust an answer of another shape", async () => {
    await expect(home(answer(200, { kind: "free" })).readOffer({ wish: "w", title: "t", text: "x" }, signal)).rejects.toMatchObject({ code: "model_error" });
  });
});
