// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * LUM-1011 — `scripts/playwright-skip-summary.mjs` turns Playwright's JSON report into a skip
 * table and a verdict: an unexpected skip fails the job, an allowlisted one is listed.
 *
 * The script is spawned, not imported (same pattern as tests/pwa/checkPwaDist.test.ts).
 * `fixtures/playwright-results-real.json` is a REAL report from Playwright's JSON reporter
 * (trimmed, paths replaced); it pins the shape the hand-written reports below imitate, so a
 * Playwright upgrade that changes the shape turns this suite red first.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, describe, expect, it } from "vitest";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const script = path.join(__dirname, "..", "..", "scripts", "playwright-skip-summary.mjs");
const realReport = path.join(__dirname, "fixtures", "playwright-results-real.json");

type Annotation = { type: string; description?: string };
type FixtureTest = {
  file: string;
  title: string;
  status: "expected" | "unexpected" | "flaky" | "skipped";
  project?: string;
  annotations?: Annotation[];
  resultAnnotations?: Annotation[];
  /** Nest the spec this many suites deep (default 1). */
  depth?: number;
};

const dirs: string[] = [];
afterEach(() => {
  while (dirs.length) rmSync(dirs.pop()!, { recursive: true, force: true });
});

function tmp(): string {
  const dir = mkdtempSync(path.join(tmpdir(), "lumogis-skip-summary-"));
  dirs.push(dir);
  return dir;
}

function report(tests: FixtureTest[], unexpected = 0) {
  const suites = tests.map((t) => {
    const spec = {
      title: t.title,
      file: t.file,
      tests: [
        {
          projectName: t.project ?? "chromium",
          status: t.status,
          annotations: t.annotations ?? [],
          results: [{ status: t.status === "skipped" ? "skipped" : "passed", annotations: t.resultAnnotations ?? [] }],
        },
      ],
    };
    let node: Record<string, unknown> = { title: t.file, file: t.file, specs: [spec] };
    for (let i = 1; i < (t.depth ?? 1); i += 1) node = { title: "nested", file: t.file, suites: [node] };
    return node;
  });
  return { config: {}, suites, errors: [], stats: { expected: 0, unexpected, flaky: 0, skipped: 0 } };
}

function run(reportJson: unknown, opts: { summary?: boolean } = { summary: true }) {
  const dir = tmp();
  const file = path.join(dir, "results.json");
  writeFileSync(file, typeof reportJson === "string" ? reportJson : JSON.stringify(reportJson));
  const summaryFile = path.join(dir, "summary.md");
  const env: NodeJS.ProcessEnv = { ...process.env };
  delete env.GITHUB_STEP_SUMMARY;
  if (opts.summary) env.GITHUB_STEP_SUMMARY = summaryFile;
  const r = spawnSync(process.execPath, [script, file], { encoding: "utf8", env });
  return { ...r, summary: existsSync(summaryFile) ? readFileSync(summaryFile, "utf8") : "" };
}

const OLLAMA_SKIP: FixtureTest = {
  file: "admin_ollama_mutations.spec.ts",
  title: "pulls a model",
  status: "skipped",
  annotations: [{ type: "skip", description: "Set LUMOGIS_E2E_EXPECT_OLLAMA=1 to run the real-model proof." }],
};
const PASS: FixtureTest = { file: "a.spec.ts", title: "passes", status: "expected" };

describe("playwright-skip-summary.mjs", () => {
  it("exits 0 and lists allowed skips when every skip matches the allowlist", () => {
    const r = run(report([PASS, { ...PASS, title: "passes too" }, OLLAMA_SKIP]));
    expect(r.status).toBe(0);
    expect(r.summary).toContain("pulls a model");
    expect(r.summary).toContain("Allowed");
    expect(r.summary).toContain("label-gated web-e2e-ollama lane");
  });

  it("exits 1 on a skip whose reason is not allowlisted", () => {
    const r = run(
      report([
        {
          file: "settings_nav.spec.ts",
          title: "admin sees the nav",
          status: "skipped",
          annotations: [{ type: "skip", description: "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required)." }],
        },
      ]),
    );
    expect(r.status).toBe(1);
    expect(r.stdout).toContain("::error");
    expect(r.stdout).toContain("settings_nav.spec.ts");
    expect(r.summary).toContain("NOT ALLOWED");
  });

  it("exits 1 on a bare skip (no reason) in a passing run", () => {
    const r = run(report([PASS, { file: "b.spec.ts", title: "bare", status: "skipped", annotations: [{ type: "skip" }] }]));
    expect(r.status).toBe(1);
    expect(r.stdout).toContain("b.spec.ts");
  });

  it("does not count annotation-less skips as unexpected when the run already failed", () => {
    const fallout: FixtureTest[] = ["x", "y", "z"].map((n) => ({
      file: "dependent.spec.ts",
      title: `never ran ${n}`,
      status: "skipped" as const,
    }));
    const r = run(report([{ file: "setup.spec.ts", title: "claim", status: "unexpected" }, ...fallout], 1));
    expect(r.status).toBe(0);
    expect(r.summary).toContain("did not run (earlier failure): 3");
    // Each one is named, so a reviewer can tell fallout from a bare skip.
    expect(r.summary).toContain("never ran x");
    expect(r.summary).toContain("dependent.spec.ts");
  });

  it("reads skip reasons from result annotations as well as test annotations", () => {
    const r = run(
      report([
        {
          ...OLLAMA_SKIP,
          annotations: [],
          resultAnnotations: [{ type: "skip", description: "Set LUMOGIS_E2E_EXPECT_OLLAMA=1" }],
        },
      ]),
    );
    expect(r.status).toBe(0);
    expect(r.summary).toContain("Allowed");
  });

  it("walks nested suites", () => {
    const r = run(report([{ ...OLLAMA_SKIP, depth: 3 }, { ...PASS, depth: 3 }]));
    expect(r.status).toBe(0);
    expect(r.summary).toContain("pulls a model");
    expect(r.summary).toContain("passed 1");
  });

  it("exits 2 on a missing file", () => {
    const r = spawnSync(process.execPath, [script, path.join(tmp(), "nope.json")], { encoding: "utf8" });
    expect(r.status).toBe(2);
  });

  it("exits 2 on invalid JSON", () => {
    expect(run("{ not json").status).toBe(2);
  });

  it("writes to stdout when GITHUB_STEP_SUMMARY is unset", () => {
    const r = run(report([PASS, OLLAMA_SKIP]), { summary: false });
    expect(r.status).toBe(0);
    expect(r.stdout).toContain("pulls a model");
  });

  it("emits one ::warning per spec and reason, not per test", () => {
    const three = ["one", "two", "three"].map((n) => ({ ...OLLAMA_SKIP, title: n }));
    const r = run(report(three));
    expect(r.status).toBe(0);
    expect(r.stdout.match(/::warning file=/g)).toHaveLength(1);
    expect(r.stdout).toContain("3 skipped");
  });

  it("an allowlisted reason in the wrong spec is unexpected", () => {
    const r = run(report([{ ...OLLAMA_SKIP, file: "settings_nav.spec.ts" }]));
    expect(r.status).toBe(1);
  });

  it("an allowlisted spec skipping for a different reason is unexpected", () => {
    const r = run(report([{ ...OLLAMA_SKIP, file: "admin_ollama_mutations.spec.ts", annotations: [{ type: "skip", description: "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required)." }] }]));
    expect(r.status).toBe(1);
    expect(r.stdout).toContain("::error file=admin_ollama_mutations.spec.ts::unexpected skip");
  });

  it("lists flaky tests with a warning and exits 0", () => {
    const r = run(report([PASS, { file: "f.spec.ts", title: "sometimes", status: "flaky" }]));
    expect(r.status).toBe(0);
    expect(r.summary).toContain("sometimes");
    expect(r.stdout.match(/::warning file=f\.spec\.ts/g)).toHaveLength(1);
  });

  it("parses the real report: the counts match its stats and the unallowed skips fail", () => {
    const real = JSON.parse(readFileSync(realReport, "utf8")) as {
      stats: { expected: number; flaky: number; skipped: number };
    };
    const r = spawnSync(process.execPath, [script, realReport], { encoding: "utf8", env: { ...process.env, GITHUB_STEP_SUMMARY: "" } });
    expect(r.stdout).toContain(`passed ${real.stats.expected}`);
    expect(r.stdout).toContain(`flaky ${real.stats.flaky}`);
    // 1 allowlisted (lan_signin) + 4 unexpected = the report's skipped count.
    expect(r.stdout).toContain("skipped-allowed 1");
    expect(r.stdout).toContain("skipped-unexpected 4");
    expect(1 + 4).toBe(real.stats.skipped);
    expect(r.status).toBe(1);
  });
});
