// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — which address should a phone open?

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  inviteQrUrl,
  normaliseOrigin,
  readStoredPhoneAddress,
  rebaseOnto,
  resolvePhoneAddress,
  PHONE_ADDRESS_KEY,
  type PhoneAddress,
  type PhoneAddressDeps,
} from "../../../src/pwa/install/phoneAddress";

const SECURE = "https://kq7f3r2abcdefghijklmnopqrs.homes.lumogis.app";

function loc(href: string): PhoneAddressDeps["loc"] {
  const u = new URL(href);
  return { protocol: u.protocol, hostname: u.hostname, port: u.port, origin: u.origin };
}

function deps(href: string, over: Partial<PhoneAddressDeps> = {}): PhoneAddressDeps {
  return {
    loc: loc(href),
    isAdmin: false,
    getPublic: vi.fn(async () => ({ url: null })),
    getAdmin: vi.fn(async () => ({ lan_address: null, suggested_address: null, detection_unavailable_reason: null })),
    reachable: vi.fn(async () => true),
    stored: null,
    ...over,
  };
}

const admin = (lan: string | null, suggested: string | null = null, reason: string | null = null) =>
  vi.fn(async () => ({
    lan_address: lan,
    suggested_address: suggested,
    detection_unavailable_reason: reason as never,
  }));

describe("resolvePhoneAddress", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("1. an https page is its own answer; the secure address is not asked for", async () => {
    const d = deps("https://x.homes.lumogis.app");
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "https://x.homes.lumogis.app", source: "https-origin" });
    expect(d.getPublic).not.toHaveBeenCalled();
  });

  it("2. a reachable secure address wins, and the page origin is the plain alternative", async () => {
    const d = deps("http://192.168.1.20", { getPublic: vi.fn(async () => ({ url: SECURE })) });
    expect(await resolvePhoneAddress(d)).toMatchObject({
      url: SECURE,
      source: "secure-address",
      plainAlternative: "http://192.168.1.20",
      plainAlternativeSource: "lan-origin",
      secureAddress: SECURE,
    });
  });

  it("3. an unreachable secure address falls back to the page origin", async () => {
    const d = deps("http://192.168.1.20", {
      getPublic: vi.fn(async () => ({ url: SECURE })),
      reachable: vi.fn(async () => false),
    });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "http://192.168.1.20", source: "lan-origin", secureAddress: null });
  });

  it("4. getPublic throwing falls back to the page origin", async () => {
    const d = deps("http://192.168.1.20", {
      getPublic: vi.fn(async () => {
        throw new Error("offline");
      }),
    });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "http://192.168.1.20", source: "lan-origin" });
  });

  it("5. a host the check may not run from does not ask for the secure address", async () => {
    const d = deps("http://lumogis.local");
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "http://lumogis.local", source: "lan-origin" });
    expect(d.getPublic).not.toHaveBeenCalled();
  });

  it("6. an admin on localhost gets the computer's address, with the page's port", async () => {
    const d = deps("http://localhost:8080", { isAdmin: true, getAdmin: admin("192.168.1.20") });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "http://192.168.1.20:8080", source: "admin-prefill", lanUnknown: false });
  });

  it("7. the suggestion is used when no address is set", async () => {
    const d = deps("http://localhost", { isAdmin: true, getAdmin: admin(null, "10.0.0.5") });
    expect((await resolvePhoneAddress(d)).url).toBe("http://10.0.0.5");
  });

  it("8. a member on localhost gets nothing, and never asks the admin route", async () => {
    const d = deps("http://localhost");
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: null, source: null });
    expect(d.getAdmin).not.toHaveBeenCalled();
  });

  it("9. a stored address on localhost; the admin route is not asked", async () => {
    const d = deps("http://localhost", { isAdmin: true, stored: "http://192.168.1.30" });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: "http://192.168.1.30", source: "stored" });
    expect(d.getAdmin).not.toHaveBeenCalled();
  });

  it("10. secure address reachable and a stored address → secure, with the stored one as the plain alternative", async () => {
    const d = deps("http://localhost", { stored: "http://192.168.1.30", getPublic: vi.fn(async () => ({ url: SECURE })) });
    expect(await resolvePhoneAddress(d)).toMatchObject({
      source: "secure-address",
      plainAlternative: "http://192.168.1.30",
      plainAlternativeSource: "stored",
    });
  });

  it("11. the admin read failing leaves the address unknown", async () => {
    const d = deps("http://localhost", {
      isAdmin: true,
      getAdmin: vi.fn(async () => {
        throw new Error("403");
      }),
    });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: null, lanUnknown: true });
  });

  it("12. the real fresh-install answer (null/null, no secure address) is 'unknown'", async () => {
    const d = deps("http://localhost", { isAdmin: true, getAdmin: admin(null, null) });
    expect(await resolvePhoneAddress(d)).toMatchObject({ url: null, source: null, lanUnknown: true });
  });

  it("13. secure reachable, nothing else known → the secure address, no plain alternative, still lanUnknown", async () => {
    const d = deps("http://localhost", {
      isAdmin: true,
      getAdmin: admin(null, null),
      getPublic: vi.fn(async () => ({ url: SECURE })),
    });
    expect(await resolvePhoneAddress(d)).toMatchObject({
      source: "secure-address",
      plainAlternative: null,
      plainAlternativeSource: null,
      lanUnknown: true,
    });
  });

  it("14. the admin read starts before the probe finishes (parallel, not serial)", async () => {
    vi.useFakeTimers();
    const getAdmin = admin("192.168.1.20");
    const d = deps("http://localhost", {
      isAdmin: true,
      getAdmin,
      getPublic: vi.fn(async () => ({ url: SECURE })),
      reachable: vi.fn(() => new Promise<boolean>((r) => setTimeout(() => r(true), 4000))),
    });
    const p = resolvePhoneAddress(d);
    await vi.advanceTimersByTimeAsync(10);
    expect(getAdmin).toHaveBeenCalledTimes(1);
    expect(d.reachable).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(4000);
    expect((await p).source).toBe("secure-address");
  });

  it("15. a name host is flagged; an IP is not", async () => {
    expect((await resolvePhoneAddress(deps("http://lumogis.local"))).hostIsName).toBe(true);
    expect((await resolvePhoneAddress(deps("http://192.168.1.20"))).hostIsName).toBe(false);
  });

  it("16. the prefill takes the page's port, and drops port 80", async () => {
    const a = await resolvePhoneAddress(deps("http://localhost:8080", { isAdmin: true, getAdmin: admin("192.168.1.20") }));
    expect(a.url).toBe("http://192.168.1.20:8080");
    const b = await resolvePhoneAddress(deps("http://localhost:80", { isAdmin: true, getAdmin: admin("192.168.1.20") }));
    expect(b.url).toBe("http://192.168.1.20");
  });

  it("17. https://localhost is not an https origin: it falls to the computer's address; no secure lookup", async () => {
    const d = deps("https://localhost:8443", { isAdmin: true, getAdmin: admin("192.168.1.20") });
    expect(await resolvePhoneAddress(d)).toMatchObject({ source: "admin-prefill", url: "http://192.168.1.20:8443" });
    expect(d.getPublic).not.toHaveBeenCalled();
  });

  it("18. plainAlternativeSource says where the plain address came from", async () => {
    const pub = () => vi.fn(async () => ({ url: SECURE }));
    expect(
      (await resolvePhoneAddress(deps("http://localhost", { stored: "http://192.168.1.30", getPublic: pub() })))
        .plainAlternativeSource,
    ).toBe("stored");
    expect(
      (await resolvePhoneAddress(deps("http://localhost", { isAdmin: true, getAdmin: admin("192.168.1.20"), getPublic: pub() })))
        .plainAlternativeSource,
    ).toBe("admin-prefill");
    expect((await resolvePhoneAddress(deps("http://192.168.1.20", { getPublic: pub() }))).plainAlternativeSource).toBe(
      "lan-origin",
    );
  });

  it("19. detectionCannotWork follows Core's reason", async () => {
    for (const [reason, expected] of [
      ["docker_desktop", true],
      ["helper_image_missing", true],
      ["failed", false],
      [null, false],
    ] as const) {
      const d = deps("http://localhost", { isAdmin: true, getAdmin: admin(null, null, reason) });
      expect((await resolvePhoneAddress(d)).detectionCannotWork).toBe(expected);
    }
  });
});

const addr = (over: Partial<PhoneAddress>): PhoneAddress => ({
  url: null,
  source: null,
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: false,
  detectionCannotWork: false,
  hostIsName: false,
  ...over,
});

describe("inviteQrUrl", () => {
  const PINNED = "http://lumogis.example/invite?token=t";
  const REL = "/invite?token=t";
  const secure = addr({ secureAddress: SECURE, url: SECURE, source: "secure-address" });

  it("(a) a pinned non-loopback link is unchanged", () => {
    expect(inviteQrUrl(PINNED, secure, false)).toBe(PINNED);
  });
  it("(b) a relative link goes onto the secure address", () => {
    expect(inviteQrUrl(REL, secure, false)).toBe(`${SECURE}/invite?token=t`);
  });
  it("(b') usePlain moves it to a plain alternative that is not typed", () => {
    const a = addr({ ...secure, plainAlternative: "http://192.168.1.20", plainAlternativeSource: "admin-prefill" });
    expect(inviteQrUrl(REL, a, true)).toBe("http://192.168.1.20/invite?token=t");
  });
  it("(b''') usePlain is ignored when the plain alternative was typed (R11)", () => {
    const a = addr({ ...secure, plainAlternative: "http://192.168.1.50", plainAlternativeSource: "stored" });
    expect(inviteQrUrl(REL, a, true)).toBe(`${SECURE}/invite?token=t`);
  });
  it("(b'') an absolute loopback link + a secure address → the secure origin", () => {
    expect(inviteQrUrl("http://localhost/invite?token=t", secure, false)).toBe(`${SECURE}/invite?token=t`);
  });
  it("(c) a relative link onto the page's own or the admin-prefill address", () => {
    expect(inviteQrUrl(REL, addr({ url: "http://192.168.1.20", source: "lan-origin" }), false)).toBe(
      "http://192.168.1.20/invite?token=t",
    );
    expect(inviteQrUrl(REL, addr({ url: "http://192.168.1.20", source: "admin-prefill" }), false)).toBe(
      "http://192.168.1.20/invite?token=t",
    );
  });
  it("(c'') on the secure address page itself, a relative link goes onto that origin", () => {
    expect(inviteQrUrl(REL, addr({ url: SECURE, source: "https-origin" }), false)).toBe(`${SECURE}/invite?token=t`);
  });
  it("(c') a typed address NEVER carries an invite (R11, the shared-computer case)", () => {
    expect(inviteQrUrl(REL, addr({ url: "http://192.168.1.50", source: "stored" }), false)).toBeNull();
  });
  it("(d) nothing safe → null", () => {
    expect(inviteQrUrl("http://localhost/invite?token=t", addr({}), false)).toBeNull();
    expect(inviteQrUrl(REL, addr({ url: null }), false)).toBeNull();
  });
});

describe("normaliseOrigin", () => {
  it.each([
    ["192.168.1.20", "http://192.168.1.20"],
    ["192.168.1.20:8080", "http://192.168.1.20:8080"],
    ["http://192.168.1.20:8080/", "http://192.168.1.20:8080"],
    ["10.0.0.5", "http://10.0.0.5"],
    ["172.16.0.9", "http://172.16.0.9"],
    ["lumogis-dev", "http://lumogis-dev"],
    ["lumogis.local", "http://lumogis.local"],
    ["nas.home.arpa", "http://nas.home.arpa"],
    ["https://k.homes.lumogis.app", "https://k.homes.lumogis.app"],
  ])("accepts %s", (input, out) => {
    expect(normaliseOrigin(input)).toBe(out);
  });

  it.each([
    "localhost",
    "localhost:8080",
    "http://127.0.0.1",
    "ftp://x",
    "http://u:p@x",
    "http://x/path",
    "http://x/?q",
    "javascript:alert(1)",
    "",
    "https://attacker.example",
    "http://a.b",
    "8.8.8.8",
    "0.0.0.0",
    "169.254.1.1",
    "100.64.0.1",
    "172.32.0.1",
    "http://k.homes.lumogis.app",
    "[2001:db8::1]",
    "http://[fd00::1]:8080",
    "[::ffff:8.8.8.8]",
  ])("refuses %j", (input) => {
    expect(normaliseOrigin(input)).toBeNull();
  });

  it("a stored value written before the rule is read as null", () => {
    localStorage.setItem(PHONE_ADDRESS_KEY, "https://attacker.example");
    expect(readStoredPhoneAddress()).toBeNull();
    localStorage.setItem(PHONE_ADDRESS_KEY, "http://192.168.1.30");
    expect(readStoredPhoneAddress()).toBe("http://192.168.1.30");
  });
});

describe("rebaseOnto", () => {
  it("keeps path, query and hash; replaces the origin", () => {
    expect(rebaseOnto("http://192.168.1.20", "http://localhost/invite?token=abc")).toBe("http://192.168.1.20/invite?token=abc");
    expect(rebaseOnto("http://192.168.1.20", "/invite?token=abc")).toBe("http://192.168.1.20/invite?token=abc");
    expect(rebaseOnto("http://192.168.1.20", "https://evil.example/invite?token=abc")).toBe(
      "http://192.168.1.20/invite?token=abc",
    );
  });
});
