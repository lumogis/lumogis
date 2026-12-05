#!/usr/bin/env node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — turn Playwright's JSON report into a skip table and a pass/fail verdict on skips.
//
//   node scripts/playwright-skip-summary.mjs <results.json>
//
// Why: a spec that skips looks identical to a spec that passed, in a green tick. This lane runs
// on every push, so a skip that nobody chose must turn the job red, and a skip somebody did
// choose must say why, in the run summary where the tick is.
//
// Exit codes: 0 = every skip is on the allowlist (or the run already failed on its own),
//             1 = at least one unexpected skip, 2 = the report is missing or not valid JSON.
//
// No dependencies: Node built-ins only. Exported only for its own CLI; the Vitest test spawns it.

import { appendFileSync, readFileSync } from "node:fs";
import path from "node:path";

/**
 * The only skips a green run may contain. A skip is allowed only when BOTH the spec file's base
 * name AND the reason match, so another spec cannot hide a skip by reusing a message.
 * Any further entry needs a reason and an `issue` (see the plan's triage rule, LUM-1011).
 */
export const ALLOWED_SKIPS = [
  {
    spec: "admin_ollama_mutations.spec.ts",
    pattern: /LUMOGIS_E2E_EXPECT_OLLAMA/,
    reason:
      "Real-model specs run in the label-gated web-e2e-ollama lane (ADR 064 / ADR 087); this stack has no Ollama.",
  },
  {
    spec: "capture-inbox-archive-live.spec.ts",
    pattern: /LUMOGIS_E2E_EXPECT_OLLAMA/,
    reason:
      "Real-model specs run in the label-gated web-e2e-ollama lane (ADR 064 / ADR 087); this stack has no Ollama.",
  },
  {
    // LUM-994's real-model saved-chat spec. Unlike the two above it is not in the
    // web-e2e-ollama lane (`make web-e2e-ollama-prove` names only those two); it runs by hand.
    spec: "chat-saved-live.spec.ts",
    pattern: /LUMOGIS_E2E_EXPECT_OLLAMA/,
    reason:
      "Real-model spec, run by hand against a stack with Ollama (see its header; ADR 064); this stack has no Ollama.",
    issue: "LUM-994",
  },
  {
    spec: "first_answer_timing.spec.ts",
    pattern: /LUMOGIS_E2E_EXPECT_OLLAMA/,
    reason:
      "Real-model specs run in the label-gated web-e2e-ollama lane (ADR 064 / ADR 087); this stack has no Ollama.",
    issue: "LUM-1009",
  },
  {
    spec: "lan_signin.spec.ts",
    pattern: /LUMOGIS_E2E_LAN_BASE_URL/,
    reason: "Needs a second host name that resolves to the stack; the CI runner has none.",
  },
  {
    spec: "phone_install.spec.ts",
    pattern: /needs a loopback base URL/,
    reason: "The stored phone address is read only on a loopback page; this base URL is not one.",
    issue: "LUM-988",
  },
  {
    spec: "household-sharing-live.spec.ts",
    pattern: /LUMOGIS_E2E_NO_EMBEDDER/,
    reason:
      "Document sharing needs an indexed document; the slim stack has no embedder (Later in LUM-1011).",
  },
];

function fail(code, message) {
  process.stderr.write(`playwright-skip-summary: ${message}\n`);
  process.exit(code);
}

const reportPath = process.argv[2];
if (!reportPath) fail(2, "usage: playwright-skip-summary.mjs <results.json>");

let report;
try {
  report = JSON.parse(readFileSync(reportPath, "utf8"));
} catch (err) {
  fail(2, `cannot read ${reportPath} as JSON (${err instanceof Error ? err.message : err})`);
}
if (!report || typeof report !== "object" || !Array.isArray(report.suites)) {
  fail(2, `${reportPath} is not a Playwright JSON report (no "suites" array)`);
}

/** Every test, flattened, with its spec file and full title. */
function collect(suites, out = []) {
  for (const suite of suites ?? []) {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests ?? []) {
        out.push({ file: spec.file ?? suite.file ?? "", title: spec.title ?? "", test });
      }
    }
    collect(suite.suites, out);
  }
  return out;
}

function skipReason(test) {
  const lists = [test.annotations ?? []];
  for (const result of test.results ?? []) lists.push(result.annotations ?? []);
  for (const list of lists) {
    for (const a of list) {
      if ((a.type === "skip" || a.type === "fixme") && a.description) return String(a.description);
    }
  }
  return "";
}

const all = collect(report.suites);
const counts = { passed: 0, failed: 0, flaky: 0, skippedAllowed: 0, skippedUnexpected: 0, didNotRun: 0 };
const flaky = [];
const rows = [];
const didNotRun = [];
const runAlreadyFailed = (report.stats?.unexpected ?? 0) > 0;

for (const { file, title, test } of all) {
  const spec = path.basename(file);
  const project = test.projectName ?? "";
  switch (test.status) {
    case "expected":
      counts.passed += 1;
      break;
    case "unexpected":
      counts.failed += 1;
      break;
    case "flaky":
      counts.flaky += 1;
      flaky.push({ project, spec, title });
      break;
    case "skipped": {
      const reason = skipReason(test);
      if (!reason) {
        if (runAlreadyFailed) {
          // A test that never ran after a failure (serial group, setup dependency): fallout, not a choice.
          counts.didNotRun += 1;
          didNotRun.push({ project, spec, title });
        } else {
          counts.skippedUnexpected += 1;
          rows.push({ project, spec, title, reason: "(no reason: a bare test.skip())", allowed: false });
        }
        break;
      }
      const hit = ALLOWED_SKIPS.find((a) => a.spec === spec && a.pattern.test(reason));
      if (hit) counts.skippedAllowed += 1;
      else counts.skippedUnexpected += 1;
      rows.push({ project, spec, title, reason, allowed: Boolean(hit), allowReason: hit?.reason });
      break;
    }
    default:
      break;
  }
}

const cell = (text) => String(text).replace(/\|/g, "\\|").replace(/\r?\n/g, " ");
const lines = [];
lines.push("### Playwright skips (LUM-1011)", "");
lines.push(
  `passed ${counts.passed} · failed ${counts.failed} · flaky ${counts.flaky} · ` +
    `skipped-allowed ${counts.skippedAllowed} · skipped-unexpected ${counts.skippedUnexpected} · ` +
    `did not run (earlier failure): ${counts.didNotRun}`,
  "",
);
if (rows.length > 0) {
  lines.push("| Project | Spec | Test | Reason | Allowed? |", "| --- | --- | --- | --- | --- |");
  for (const r of rows) {
    const verdict = r.allowed ? `Allowed — ${r.allowReason}` : "**NOT ALLOWED**";
    lines.push(`| ${cell(r.project)} | ${cell(r.spec)} | ${cell(r.title)} | ${cell(r.reason)} | ${cell(verdict)} |`);
  }
  lines.push("");
} else {
  lines.push("No skipped tests with a reason.", "");
}
if (flaky.length > 0) {
  lines.push("**Flaky (passed on retry):**", "");
  for (const f of flaky) lines.push(`- ${f.spec} — ${f.title} (${f.project})`);
  lines.push("");
}
if (didNotRun.length > 0) {
  lines.push("**Did not run (earlier failure):**", "");
  for (const d of didNotRun) lines.push(`- ${d.spec} — ${d.title} (${d.project})`);
  lines.push("");
}

const summary = `${lines.join("\n")}\n`;
if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary);
else process.stdout.write(summary);

// One ::warning per spec and reason, not per test; ::error for each unexpected skip.
const warned = new Set();
for (const r of rows) {
  if (!r.allowed) {
    process.stdout.write(`::error file=${r.spec}::unexpected skip: ${r.title} — ${r.reason}\n`);
    continue;
  }
  const key = `${r.spec}\u0000${r.reason}`;
  if (warned.has(key)) continue;
  warned.add(key);
  const n = rows.filter((x) => x.allowed && x.spec === r.spec && x.reason === r.reason).length;
  process.stdout.write(`::warning file=${r.spec}::${n} skipped: ${r.reason}\n`);
}
for (const f of flaky) {
  process.stdout.write(`::warning file=${f.spec}::flaky (passed on retry): ${f.title}\n`);
}
if (counts.didNotRun > 0) {
  process.stdout.write(`::warning::${counts.didNotRun} tests did not run because of an earlier failure\n`);
}

process.exit(counts.skippedUnexpected > 0 ? 1 : 0);
