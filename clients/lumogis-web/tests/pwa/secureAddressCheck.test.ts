// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-331 — the device-side reachability check.

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  canCheckFromHere,
  checkReachable,
  findReachableSecureAddress,
  isHomeNetworkHost,
  isSecurePageOrigin,
} from "../../src/pwa/secureAddressCheck";

const URL_ = "https://kq7f3r2abcdefghijklmnopqrs.homes.lumogis.app";

describe("checkReachable", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("an opaque answer means reachable; it asks no-cors without credentials", async () => {
    const f = vi.fn(async () => new Response(null, { status: 200 }));
    expect(await checkReachable(`${URL_}/`, 4000, f as unknown as typeof fetch)).toBe(true);
    const [target, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(target).toBe(`${URL_}/api/v1/health`);
    expect(init).toMatchObject({ mode: "no-cors", credentials: "omit", cache: "no-store" });
  });

  it("a network error (name blocked, bad certificate) means not reachable", async () => {
    const f = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    expect(await checkReachable(URL_, 4000, f as unknown as typeof fetch)).toBe(false);
  });

  it("gives up after the timeout", async () => {
    vi.useFakeTimers();
    const f = vi.fn(
      (_: string, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );
    const p = checkReachable(URL_, 4000, f as unknown as typeof fetch);
    await vi.advanceTimersByTimeAsync(3999);
    let settled = false;
    void p.then(() => (settled = true));
    await Promise.resolve();
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(await p).toBe(false);
  });
});

describe("where the check may run", () => {
  it.each([
    ["localhost", true],
    ["127.0.0.1", true],
    ["192.168.1.20", true],
    ["10.0.0.7", true],
    ["172.16.0.1", true],
    ["172.31.255.1", true],
    ["172.32.0.1", false],
    ["100.64.0.1", false],
    ["lumogis.tailnet.ts.net", false],
    ["8.8.8.8", false],
  ])("%s → %s", (host, ok) => {
    expect(isHomeNetworkHost(host)).toBe(ok);
    expect(canCheckFromHere({ hostname: host })).toBe(ok);
  });

  it("https pages are secure origins", () => {
    expect(isSecurePageOrigin({ protocol: "https:" })).toBe(true);
    expect(isSecurePageOrigin({ protocol: "http:" })).toBe(false);
  });
});

describe("findReachableSecureAddress", () => {
  const home = { protocol: "http:", hostname: "192.168.1.20" };
  const pub = (url: string | null) => vi.fn(async () => ({ url }));

  it("an https page → null; getPublic is not called", async () => {
    const getPublic = pub(URL_);
    expect(await findReachableSecureAddress({ protocol: "https:", hostname: "192.168.1.20" }, getPublic)).toBeNull();
    expect(getPublic).not.toHaveBeenCalled();
  });

  it("a host that may not run the check → null; getPublic is not called", async () => {
    const getPublic = pub(URL_);
    expect(await findReachableSecureAddress({ protocol: "http:", hostname: "lumogis.local" }, getPublic)).toBeNull();
    expect(getPublic).not.toHaveBeenCalled();
  });

  it("no url → null; the probe is not run", async () => {
    const reachable = vi.fn(async () => true);
    expect(await findReachableSecureAddress(home, pub(null), { reachable })).toBeNull();
    expect(reachable).not.toHaveBeenCalled();
  });

  it("unreachable → null", async () => {
    expect(await findReachableSecureAddress(home, pub(URL_), { reachable: async () => false })).toBeNull();
  });

  it("getPublic throws → null (never throws)", async () => {
    const getPublic = vi.fn(async () => {
      throw new Error("offline");
    });
    expect(await findReachableSecureAddress(home, getPublic)).toBeNull();
  });

  it("skip true → null, and the probe is NOT run (a dismissed address is never contacted)", async () => {
    const reachable = vi.fn(async () => true);
    expect(await findReachableSecureAddress(home, pub(URL_), { reachable, skip: () => true })).toBeNull();
    expect(reachable).not.toHaveBeenCalled();
  });

  it.each(["http://k.homes.lumogis.app", "https://evil.example", "https://homes.lumogis.app.evil.example", "not a url"])(
    "refuses %s as a secure address, without probing it",
    async (bad) => {
      const reachable = vi.fn(async () => true);
      expect(await findReachableSecureAddress(home, pub(bad), { reachable })).toBeNull();
      expect(reachable).not.toHaveBeenCalled();
    },
  );

  it("happy path → the url", async () => {
    expect(await findReachableSecureAddress(home, pub(URL_), { reachable: async () => true })).toBe(URL_);
  });
});
