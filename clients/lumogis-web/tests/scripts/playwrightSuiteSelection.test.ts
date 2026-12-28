// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * `playwright.config.ts` picks the specs: LUMOGIS_E2E_SUITE=journey runs the core journeys, and
 * LUMOGIS_E2E_EXTRA_SPECS lets a caller add spec files to that set. The config is exercised the way
 * a run loads it: `playwright test --list` in a child process (no stack needed), then the listed
 * files are read back per project. A bad request fails at config load, so those cases only look
 * at the exit status and the message. LUMOGIS_E2E_SHARD splits a run the same way.
 */
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { beforeAll, describe, expect, it } from "vitest";

const here = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.join(here, "..", "..");

type Listed = Record<string, string[]>;

function playwrightList(env: Record<string, string>) {
  const clean = { ...process.env } as Record<string, string | undefined>;
  for (const key of ["LUMOGIS_E2E_SUITE", "LUMOGIS_E2E_EXTRA_SPECS", "LUMOGIS_E2E_SHARD", "CI"]) {
    delete clean[key];
  }
  return spawnSync("npx", ["playwright", "test", "--list", "--reporter=json"], {
    cwd: webRoot,
    encoding: "utf8",
    env: { ...clean, ...env },
    timeout: 50_000,
    maxBuffer: 64 * 1024 * 1024,
  });
}

type JsonSuite = { specs?: { file: string; tests: { projectName: string }[] }[]; suites?: JsonSuite[] };

function filesPerProject(stdout: string): Listed {
  const out: Record<string, Set<string>> = {};
  const walk = (suite: JsonSuite) => {
    for (const spec of suite.specs ?? []) {
      for (const t of spec.tests) (out[t.projectName] ??= new Set()).add(spec.file);
    }
    for (const child of suite.suites ?? []) walk(child);
  };
  for (const suite of (JSON.parse(stdout) as JsonSuite).suites ?? []) walk(suite);
  return Object.fromEntries(Object.entries(out).map(([k, v]) => [k, [...v].sort()]));
}

describe("playwright.config.ts suite selection", () => {
  let journey: Listed;
  let withExtra: Listed;

  beforeAll(() => {
    const a = playwrightList({ LUMOGIS_E2E_SUITE: "journey" });
    expect(a.status, a.stderr).toBe(0);
    journey = filesPerProject(a.stdout);
    const b = playwrightList({
      LUMOGIS_E2E_SUITE: "journey",
      LUMOGIS_E2E_EXTRA_SPECS: "settings_structure,chat_drawer,setup_first_admin",
    });
    expect(b.status, b.stderr).toBe(0);
    withExtra = filesPerProject(b.stdout);
  }, 120_000);

  it("journey lists the core journeys (plus the setup projects) and not the rest", () => {
    expect(journey["chromium"]).toContain("search.spec.ts");
    expect(journey["chromium"]).toContain("chat_journey.spec.ts");
    expect(journey["chromium"]).not.toContain("settings_structure.spec.ts");
    expect(journey["chromium"]).not.toContain("chat_drawer.spec.ts");
    expect(journey["setup-claim"]).toEqual(["setup_first_admin.spec.ts"]);
    expect(journey["setup-household"]).toEqual(["household.setup.ts"]);
  });

  it("a shared-user journey spec runs under chromium-smoke-shared-user only", () => {
    expect(journey["chromium-smoke-shared-user"]).toContain("privacy_mode_hint.spec.ts");
    expect(journey["chromium"]).not.toContain("privacy_mode_hint.spec.ts");
  });

  it("extra specs join the journey set and nothing else does", () => {
    expect(withExtra["chromium"]).toEqual(
      [...journey["chromium"], "settings_structure.spec.ts", "chat_drawer.spec.ts"].sort(),
    );
    expect(withExtra["chromium"]).not.toContain("email_send.spec.ts");
    expect(withExtra["chromium-smoke-shared-user"]).toEqual(journey["chromium-smoke-shared-user"]);
  });

  it("setup_first_admin in the extras is ignored: it stays only the setup-claim project", () => {
    expect(withExtra["setup-claim"]).toEqual(["setup_first_admin.spec.ts"]);
    expect(withExtra["chromium"]).not.toContain("setup_first_admin.spec.ts");
  });
});

describe("playwright.config.ts refuses a bad extra-spec request at load", () => {
  it("a name with no spec file", () => {
    const r = playwrightList({ LUMOGIS_E2E_SUITE: "journey", LUMOGIS_E2E_EXTRA_SPECS: "no_such_spec" });
    expect(r.status).not.toBe(0);
    expect(`${r.stdout}${r.stderr}`).toContain("no_such_spec.spec.ts, which does not exist");
  }, 60_000);

  it("a name that is not a plain spec name", () => {
    const r = playwrightList({ LUMOGIS_E2E_SUITE: "journey", LUMOGIS_E2E_EXTRA_SPECS: "../x" });
    expect(r.status).not.toBe(0);
    expect(`${r.stdout}${r.stderr}`).toContain("bad spec name");
  }, 60_000);

  it("extras with the full suite", () => {
    const r = playwrightList({ LUMOGIS_E2E_SUITE: "full", LUMOGIS_E2E_EXTRA_SPECS: "chat_drawer" });
    expect(r.status).not.toBe(0);
    expect(`${r.stdout}${r.stderr}`).toContain("needs LUMOGIS_E2E_SUITE=journey");
  }, 60_000);
});

describe("playwright.config.ts LUMOGIS_E2E_SHARD", () => {
  it("the shards together run every spec file, each shard with the setup projects", () => {
    // As CI runs it: on a fresh stack the setup projects are dependencies, not sharded specs.
    const list = (env: Record<string, string>) => {
      const r = playwrightList({ LUMOGIS_E2E_FRESH_STACK: "1", ...env });
      expect(r.status, r.stderr).toBe(0);
      return filesPerProject(r.stdout);
    };
    const specs = (l: Listed) => [...(l["chromium"] ?? []), ...(l["chromium-smoke-shared-user"] ?? [])];
    const all = specs(list({}));
    const shards = ["1/3", "2/3", "3/3"].map((v) => list({ LUMOGIS_E2E_SHARD: v }));
    for (const s of shards) {
      expect(s["setup-claim"]).toEqual(["setup_first_admin.spec.ts"]);
      expect(specs(s).length).toBeLessThan(all.length);
    }
    expect([...new Set(shards.flatMap(specs))].sort()).toEqual([...new Set(all)].sort());
  }, 120_000);

  it.each(["", "4/3", "0/3", "1", "1/3 "])("refuses %j at load", (value) => {
    const r = playwrightList({ LUMOGIS_E2E_SHARD: value });
    expect(r.status).not.toBe(0);
    expect(`${r.stdout}${r.stderr}`).toContain("LUMOGIS_E2E_SHARD must look like");
  }, 60_000);
});
