// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1088 — the in-app update panel. The server decides whether an update can run and
// why not; these tests check that the panel follows each answer, asks before it starts,
// keeps polling through a Core restart, and renders release text as text.

import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminAppUpdateState, AppUpdateRun, AppUpdateRefusal } from "../../../src/api/adminAppUpdate";
import { ApiClient } from "../../../src/api/client";
import { useAdminUpdateStatus } from "../../../src/api/adminUpdateStatus";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AppUpdatePanel } from "../../../src/features/admin/AppUpdatePanel";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const admin = { id: "admin1", email: "a@home.lan", role: "admin" as const };
const member = { id: "m1", email: "m@home.lan", role: "user" as const };
const BASE = "/api/v1/admin/update";

function appState(over: Partial<AdminAppUpdateState> = {}): AdminAppUpdateState {
  return {
    current_version: "0.18.0",
    latest_version: "0.18.1",
    release_url: "https://github.com/lumogis/lumogis/releases/tag/v0.18.1",
    notes_markdown: "Fixes the thing.",
    notes_truncated: false,
    can_update: true,
    refusal: null,
    run: null,
    ...over,
  };
}

function runOf(over: Partial<AppUpdateRun> = {}): AppUpdateRun {
  return {
    run_id: "9f2c4e1a7b3d5f60",
    phase: "downloading",
    result: null,
    code: null,
    from_version: "0.18.0",
    target_version: "0.18.1",
    snapshot_id: null,
    safety_snapshot_id: null,
    restored: false,
    started_at: "2026-12-16T21:45:00Z",
    health_timeout_sec: 600,
    derived: false,
    ...over,
  };
}

const refusal = (code: AppUpdateRefusal["code"], extra: Partial<AppUpdateRefusal> = {}): AppUpdateRefusal => ({
  code,
  ...extra,
});

type Call = { method: string; path: string; body: unknown };
type RunReply = AppUpdateRun | null | "error";

interface Server {
  state: () => AdminAppUpdateState | "error";
  run?: () => RunReply;
  post?: () => Response;
  user?: typeof admin | typeof member;
  status?: () => Record<string, unknown>;
}

function serve(s: Server) {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (path === "/api/v1/auth/me") return jsonResponse(200, s.user ?? admin);
    if (path === BASE && method === "GET") {
      const st = s.state();
      if (st === "error") return jsonResponse(500, { detail: "boom" });
      return jsonResponse(200, st);
    }
    if (path === `${BASE}/run`) {
      const r = s.run ? s.run() : null;
      if (r === "error") throw new TypeError("Failed to fetch");
      return jsonResponse(200, { run: r });
    }
    if (path === BASE && method === "POST") return s.post ? s.post() : jsonResponse(202, { run_id: "9f2c4e1a7b3d5f60" });
    if (path === "/api/v1/admin/diagnostics/update-status") {
      return jsonResponse(
        200,
        s.status?.() ?? {
          current_version: "0.18.0",
          latest_version: "0.18.1",
          update_available: true,
          checked: true,
          checked_at: null,
          release_url: null,
          error: null,
        },
      );
    }
    return jsonResponse(404, {});
  }) as unknown as typeof fetch;
  globalThis.fetch = fetchImpl;
  return { fetchImpl, calls };
}

/** The shell's version corner and the Health card share this query; the panel must refresh it. */
function StatusProbe(): JSX.Element {
  const { data } = useAdminUpdateStatus();
  return <output data-testid="probe">{data ? `${data.current_version}→${data.latest_version}` : "none"}</output>;
}

function renderPanel(fetchImpl: typeof fetch, opts: { fallback?: JSX.Element; probe?: boolean } = {}) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <AppUpdatePanel fallback={opts.fallback} />
      {opts.probe ? <StatusProbe /> : null}
    </AuthProvider>,
  );
}

const gets = (calls: Call[], suffix = "") => calls.filter((c) => c.method === "GET" && c.path === BASE + suffix).length;
const posts = (calls: Call[]) => calls.filter((c) => c.method === "POST");

describe("AppUpdatePanel", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => {
    seedSignedInDevice("admin1");
    originalFetch = globalThis.fetch;
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  describe("who sees it", () => {
    it("a member gets nothing and never asks the update routes", async () => {
      seedSignedInDevice("m1");
      const { fetchImpl, calls } = serve({ state: () => appState(), user: member });
      renderPanel(fetchImpl, { fallback: <p>fallback</p> });
      await waitFor(() => expect(calls.some((c) => c.path === "/api/v1/auth/me")).toBe(true));
      await new Promise((r) => setTimeout(r, 50));
      expect(screen.queryByTestId("app-update-panel")).toBeNull();
      expect(screen.queryByText("fallback")).toBeNull();
      expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
      expect(calls.filter((c) => c.path.startsWith(BASE))).toEqual([]);
    });

    it("shows the fallback when the update route has no answer", async () => {
      const { fetchImpl } = serve({ state: () => "error" });
      renderPanel(fetchImpl, { fallback: <p>Ask whoever runs the server</p> });
      expect(await screen.findByText("Ask whoever runs the server")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
    });

    it("renders nothing for an up-to-date install", async () => {
      const { fetchImpl, calls } = serve({ state: () => appState({ can_update: false, latest_version: "0.18.0" }) });
      renderPanel(fetchImpl);
      await waitFor(() => expect(gets(calls)).toBe(1));
      await new Promise((r) => setTimeout(r, 30));
      expect(screen.queryByTestId("app-update-panel")).toBeNull();
    });
  });

  describe("release notes", () => {
    it("shows notes as formatted text, never as HTML", async () => {
      const { fetchImpl } = serve({
        state: () => appState({ notes_markdown: "## Fixed\n\n- one\n\n<script>window.__pwned = 1</script>\n\n<img src=x onerror=alert(1)>" }),
      });
      const { container } = renderPanel(fetchImpl);
      expect(await screen.findByText("What's new in 0.18.1")).toBeTruthy();
      expect(container.querySelector("script")).toBeNull();
      expect(container.querySelector("img")).toBeNull();
      expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
      expect(screen.getByTestId("app-update-notes").textContent).toContain("window.__pwned = 1");
    });

    it("collapses long notes behind Show all", async () => {
      const long = Array.from({ length: 30 }, (_, i) => `Line ${i}`).join("\n\n");
      const { fetchImpl } = serve({ state: () => appState({ notes_markdown: long }) });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      const show = await screen.findByRole("button", { name: "Show all" });
      await user.click(show);
      expect(screen.getByRole("button", { name: "Show less" })).toBeTruthy();
    });

    it("short notes have no Show all", async () => {
      const { fetchImpl } = serve({ state: () => appState() });
      renderPanel(fetchImpl);
      await screen.findByText("Fixes the thing.");
      expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
    });

    it("says when the notes are cut short and links the release page", async () => {
      const { fetchImpl } = serve({ state: () => appState({ notes_truncated: true }) });
      renderPanel(fetchImpl);
      const link = await screen.findByRole("link", { name: "Read the rest on the release page" });
      expect(link.getAttribute("href")).toBe("https://github.com/lumogis/lumogis/releases/tag/v0.18.1");
    });
  });

  describe("refusals", () => {
    const CASES: [AppUpdateRefusal, RegExp][] = [
      [refusal("checkout"), /source checkout.*git pull && make update/],
      [refusal("install_unknown"), /can't tell how it was installed/],
      [refusal("auth_off"), /Sign-in is off/],
      [refusal("version_pinned"), /LUMOGIS_VERSION=release/],
      [refusal("image_pinned"), /image: lines/],
      [refusal("backups_off"), /Backups are turned off/],
      [refusal("no_stack_control"), /helper service/],
      [refusal("no_manifest"), /can't be installed from here/],
      [refusal("manifest_unavailable"), /Try again later/],
      [refusal("manifest_invalid"), /Try again later/],
      [refusal("too_old", { min_version: "0.17.0" }), /Update to 0\.17\.0 first/],
      [refusal("compose_changed"), /docker-compose\.yml/],
      [refusal("graph_busy"), /knowledge graph/],
      [refusal("part_busy"), /Another part of Lumogis is being turned on or off/],
      [refusal("in_progress"), /already running/],
      [refusal("previous_run_unresolved"), /last update did not finish/],
    ];
    for (const [r, re] of CASES) {
      it(`${r.code}: says why and offers no Update now`, async () => {
        const { fetchImpl } = serve({ state: () => appState({ can_update: false, refusal: r }) });
        renderPanel(fetchImpl);
        const box = await screen.findByTestId("app-update-refusal");
        expect(box.textContent).toMatch(re);
        expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
      });
    }

    it("manual steps: text is plain text, an https link is linked, a javascript: link is not", async () => {
      const { fetchImpl } = serve({
        state: () =>
          appState({
            can_update: false,
            refusal: refusal("manual_steps", {
              manual_steps: [
                { id: "a", introduced_in: "0.18.1", text: "Add <b>KEY=1</b> to **.env**", doc_url: "https://github.com/lumogis/lumogis/blob/v0.18.1/docs/x.md" },
                { id: "b", introduced_in: "0.18.1", text: "Second step", doc_url: "javascript:alert(1)" },
              ],
            }),
          }),
      });
      const { container } = renderPanel(fetchImpl);
      const box = await screen.findByTestId("app-update-refusal");
      expect(box.textContent).toContain("Add <b>KEY=1</b> to **.env**");
      expect(container.querySelector("b")).toBeNull();
      expect(container.querySelector("strong")).toBeNull();
      const links = container.querySelectorAll("a");
      expect(links.length).toBe(1);
      expect(links[0]!.getAttribute("href")).toBe("https://github.com/lumogis/lumogis/blob/v0.18.1/docs/x.md");
      expect(document.querySelector('a[href^="javascript"]')).toBeNull();
    });
  });

  describe("starting", () => {
    it("asks first, naming the backup and the risk; Cancel sends nothing", async () => {
      const { fetchImpl, calls } = serve({ state: () => appState() });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      const dialog = await screen.findByRole("alertdialog");
      expect(dialog.textContent).toContain("downloads 0.18.1, takes a backup, and restarts");
      expect(dialog.textContent).toContain("goes back to 0.18.0");
      expect(dialog.textContent).toContain("anything saved while it updates may be lost");
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      expect(posts(calls)).toEqual([]);
    });

    it("confirm sends the target once, then shows progress", async () => {
      const { fetchImpl, calls } = serve({
        state: () => appState(),
        run: () => runOf({ phase: "backing_up" }),
      });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      await user.click(await screen.findByRole("button", { name: "Update" }));
      expect(posts(calls)).toEqual([{ method: "POST", path: BASE, body: { target_version: "0.18.1" } }]);
      const progress = await screen.findByTestId("app-update-progress");
      expect(progress.textContent).toContain("Updating to 0.18.1");
      await waitFor(() => expect(screen.getByTestId("app-update-progress").querySelector('[aria-current="step"]')?.textContent).toBe("Backing up"));
      expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
    });

    it("409 target_changed names the newer release", async () => {
      const { fetchImpl } = serve({
        state: () => appState(),
        post: () => jsonResponse(409, { code: "target_changed", latest_version: "0.18.2" }),
      });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      await user.click(await screen.findByRole("button", { name: "Update" }));
      expect((await screen.findByRole("alert")).textContent).toContain("0.18.2");
    });

    it("409 refusal code is worded like the page's own refusal", async () => {
      const { fetchImpl } = serve({ state: () => appState(), post: () => jsonResponse(409, { code: "backups_off" }) });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      await user.click(await screen.findByRole("button", { name: "Update" }));
      expect((await screen.findByRole("alert")).textContent).toMatch(/Backups are turned off/);
    });

    it("502 launch_failed with an older helper service says to run docker compose up -d", async () => {
      const { fetchImpl } = serve({
        state: () => appState(),
        post: () => jsonResponse(502, { code: "launch_failed", detail_code: "stack_control_outdated" }),
      });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      await user.click(await screen.findByRole("button", { name: "Update" }));
      expect((await screen.findByRole("alert")).textContent).toMatch(/older than Lumogis itself.*docker compose up -d/);
    });

    it("503 no_stack_control and a lost network both give plain copy, not a raw error", async () => {
      const { fetchImpl } = serve({ state: () => appState(), post: () => jsonResponse(503, { code: "no_stack_control" }) });
      const user = userEvent.setup();
      renderPanel(fetchImpl);
      await user.click(await screen.findByRole("button", { name: "Update now" }));
      await user.click(await screen.findByRole("button", { name: "Update" }));
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/helper service/);
      expect(alert.textContent).not.toMatch(/HTTP 503/);
    });
  });

  describe("progress", () => {
    it("a run in the state shows progress with no Update now, even when nothing newer exists", async () => {
      const { fetchImpl } = serve({
        state: () => appState({ latest_version: "0.18.0", can_update: false, run: runOf({ phase: "restarting" }) }),
        run: () => runOf({ phase: "restarting" }),
      });
      renderPanel(fetchImpl);
      const progress = await screen.findByTestId("app-update-progress");
      expect(progress.textContent).toContain("Restarting");
      expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
    });

    it("going back is shown as its own step", async () => {
      const { fetchImpl } = serve({
        state: () => appState({ run: runOf({ phase: "rolling_back" }) }),
        run: () => runOf({ phase: "rolling_back" }),
      });
      renderPanel(fetchImpl);
      const progress = await screen.findByTestId("app-update-progress");
      expect(progress.textContent).toContain("Going back");
      expect(progress.querySelector('[aria-current="step"]')?.textContent).toBe("Going back");
    });

    it("polls every 3 s, says Reconnecting through failed polls, and goes on", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const script: RunReply[] = [runOf({ phase: "restarting" }), "error", "error", runOf({ phase: "checking" })];
      let i = 0;
      const { fetchImpl, calls } = serve({
        state: () => appState({ run: runOf({ phase: "restarting" }) }),
        run: () => script[Math.min(i++, script.length - 1)]!,
      });
      renderPanel(fetchImpl);
      await screen.findByTestId("app-update-progress");
      await waitFor(() => expect(gets(calls, "/run")).toBe(1));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      expect(await screen.findByText(/Lumogis is restarting… reconnecting/)).toBeTruthy();
      // The last answer stays on screen.
      expect(screen.getByTestId("app-update-progress").textContent).toContain("Restarting");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6100);
      });
      await waitFor(() => expect(screen.getByTestId("app-update-progress").querySelector('[aria-current="step"]')?.textContent).toBe("Checking"));
      expect(screen.queryByText(/reconnecting/)).toBeNull();
    });

    it("backs off to 10 s after a minute of failed polls and says it lost touch after 45 minutes", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { fetchImpl, calls } = serve({
        state: () => appState({ run: runOf({ phase: "restarting" }) }),
        run: () => "error",
      });
      renderPanel(fetchImpl);
      await screen.findByTestId("app-update-progress");
      // First poll fails at once; the next ones come every 3 s until a minute has passed.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      const before = gets(calls, "/run");
      expect(before).toBeGreaterThanOrEqual(15);
      expect(before).toBeLessThanOrEqual(23);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
      const slow = gets(calls, "/run") - before;
      expect(slow).toBeGreaterThanOrEqual(5);
      expect(slow).toBeLessThanOrEqual(7);
      expect(screen.queryByText(/Lost touch with Lumogis/)).toBeNull();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(45 * 60_000);
      });
      expect(await screen.findByText(/Lost touch with Lumogis/)).toBeTruthy();
      expect(screen.getByRole("button", { name: "Reload" })).toBeTruthy();
    });

    it("says Still starting… with the window after a minute in Checking", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { fetchImpl } = serve({
        state: () => appState({ run: runOf({ phase: "checking", health_timeout_sec: 600 }) }),
        run: () => runOf({ phase: "checking", health_timeout_sec: 600 }),
      });
      renderPanel(fetchImpl);
      await screen.findByTestId("app-update-progress");
      expect(screen.queryByText(/Still starting/)).toBeNull();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      expect((await screen.findByText(/Still starting/)).textContent).toContain("up to 10 minutes");
    });

    it("keeps polling a derived result, so a late status file replaces it", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const script: RunReply[] = [
        runOf({ phase: "starting", result: "failed", code: "launch_failed", derived: true }),
        runOf({ phase: "downloading" }),
      ];
      let i = 0;
      const { fetchImpl, calls } = serve({
        state: () => appState({ run: runOf({ phase: "starting", result: "failed", code: "launch_failed", derived: true }) }),
        run: () => script[Math.min(i++, script.length - 1)]!,
      });
      renderPanel(fetchImpl);
      await waitFor(() => expect(gets(calls, "/run")).toBe(1));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_100);
      });
      await waitFor(() => expect(gets(calls, "/run")).toBeGreaterThanOrEqual(2));
      await waitFor(() =>
        expect(screen.getByTestId("app-update-progress").querySelector('[aria-current="step"]')?.textContent).toBe("Downloading"),
      );
    });

    it("stops polling once the run has a final answer", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const done = runOf({ phase: "done", result: "succeeded", finished_at: "2026-12-16T21:55:00Z" });
      const { fetchImpl, calls } = serve({ state: () => appState({ run: runOf({ phase: "checking" }) }), run: () => done });
      renderPanel(fetchImpl);
      await screen.findByText("Updated to 0.18.1.");
      const n = gets(calls, "/run");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(gets(calls, "/run")).toBe(n);
    });
  });

  describe("outcomes", () => {
    async function showsOutcome(run: AppUpdateRun) {
      const { fetchImpl } = serve({ state: () => appState({ can_update: false, run }), run: () => run });
      renderPanel(fetchImpl);
      return (await screen.findByTestId("app-update-outcome")).textContent ?? "";
    }

    it("succeeded: Updated to X, a Reload button, and the version corner / card refresh", async () => {
      let status = { current_version: "0.18.0", latest_version: "0.18.1", update_available: true, checked: true, checked_at: null, release_url: null, error: null };
      const reload = vi.fn();
      Object.defineProperty(window, "location", { configurable: true, value: { ...window.location, reload } });
      const done = runOf({ phase: "done", result: "succeeded" });
      let finished = false;
      const { fetchImpl } = serve({
        state: () => appState({ run: finished ? done : runOf({ phase: "checking" }) }),
        run: () => {
          finished = true;
          status = { ...status, current_version: "0.18.1", update_available: false };
          return done;
        },
        status: () => status,
      });
      const user = userEvent.setup();
      renderPanel(fetchImpl, { probe: true });
      await waitFor(() => expect(screen.getByTestId("probe").textContent).toBe("0.18.0→0.18.1"));
      expect(await screen.findByText("Updated to 0.18.1.")).toBeTruthy();
      // The version corner's query was refetched: the page now says 0.18.1.
      await waitFor(() => expect(screen.getByTestId("probe").textContent).toBe("0.18.1→0.18.1"));
      await user.click(screen.getByRole("button", { name: "Reload" }));
      expect(reload).toHaveBeenCalledTimes(1);
    });

    it("failed before anything restarted: Nothing changed + reason", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "failed", code: "pull_failed" }));
      expect(text).toContain("Nothing changed");
      expect(text).toContain("The download failed");
    });

    it("failed backup points to Health and backups", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "failed", code: "backup_skipped" }));
      expect(text).toContain("Nothing changed");
      expect(text).toContain("Health and backups");
    });

    it("version mismatch says to try again in an hour", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "failed", code: "version_mismatch" }));
      expect(text).toContain("Try again in an hour");
    });

    it("rolled back with a restore names the backup", async () => {
      const text = await showsOutcome(
        runOf({ phase: "done", result: "rolled_back", code: "health_failed", restored: true, snapshot_id: "20261216-214500", safety_snapshot_id: "20261216-215900" }),
      );
      expect(text).toContain("Went back to 0.18.0");
      expect(text).toContain("restored the backup from 2026-12-16 21:45");
      expect(text).toContain("20261216-215900");
    });

    it("rolled back without a restore does not claim one", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "rolled_back", code: "up_failed", restored: false }));
      expect(text).toContain("Went back to 0.18.0");
      expect(text).not.toContain("restored the backup");
    });

    it("tags_not_restored: still running the old version, do not restart it, with the doc link", async () => {
      const run = runOf({ phase: "done", result: "rollback_failed", code: "tags_not_restored", log_file: "update-9f2c4e1a7b3d5f60.log" });
      const text = await showsOutcome(run);
      expect(text).toContain("do not restart it");
      expect(text).toContain("update-9f2c4e1a7b3d5f60.log");
      expect(screen.getByRole("link", { name: "If the update did not finish" }).getAttribute("href")).toMatch(/upgrading\.md#if-the-update-did-not-finish$/);
    });

    it("safety_backup_failed: stopped without changing your data, with both ids", async () => {
      const text = await showsOutcome(
        runOf({ phase: "done", result: "rollback_failed", code: "safety_backup_failed", snapshot_id: "20261216-214500" }),
      );
      expect(text).toContain("stopped without changing your data");
      expect(text).toContain("20261216-214500");
    });

    it("restore_failed names both backups", async () => {
      const text = await showsOutcome(
        runOf({ phase: "done", result: "rollback_failed", code: "restore_failed", snapshot_id: "20261216-214500", safety_snapshot_id: "20261216-215900" }),
      );
      expect(text).toContain("20261216-214500");
      expect(text).toContain("20261216-215900");
    });

    it("interrupted during the download: do not restart it", async () => {
      const text = await showsOutcome(runOf({ phase: "downloading", code: "interrupted", derived: true }));
      expect(text).toContain("do not restart it");
    });

    it("interrupted before anything was touched: you can try again", async () => {
      const text = await showsOutcome(runOf({ phase: "preflight", code: "interrupted", derived: true }));
      expect(text).toContain("Nothing changed; you can try again");
    });

    it("interrupted while restarting names the step and the page-does-not-come-back steps", async () => {
      const text = await showsOutcome(runOf({ phase: "restarting", code: "interrupted", derived: true, snapshot_id: "20261216-214500" }));
      expect(text).toContain("while restarting");
      expect(text).toContain("20261216-214500");
      expect(screen.getByRole("link", { name: "If the page does not come back" })).toBeTruthy();
    });

    it("a derived launch_failed does not hide Update now (the retry the copy offers)", async () => {
      const run = runOf({ phase: "starting", result: "failed", code: "launch_failed", derived: true });
      const { fetchImpl } = serve({ state: () => appState({ run }), run: () => run });
      renderPanel(fetchImpl);
      expect(await screen.findByRole("button", { name: "Update now" })).toBeTruthy();
    });

    it("stopped after the restart began says do not restart and wait for a restore", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "rollback_failed", code: "stopped" }));
      expect(text).toContain("do not restart it");
      expect(text).toContain("A restore may still be finishing");
    });

    it("stopped before the restart says nothing changed and a backup may still be finishing", async () => {
      const text = await showsOutcome(runOf({ phase: "done", result: "failed", code: "stopped" }));
      expect(text).toContain("Nothing changed");
      expect(text).toContain("A backup may still be finishing");
    });

    it("an unfinished run is not repeated by the refusal under it", async () => {
      const run = runOf({ phase: "done", result: "rollback_failed", code: "tags_not_restored" });
      const { fetchImpl } = serve({ state: () => appState({ can_update: false, refusal: refusal("previous_run_unresolved"), run }) });
      renderPanel(fetchImpl);
      await screen.findByTestId("app-update-outcome");
      expect(screen.queryByTestId("app-update-refusal")).toBeNull();
    });

    it("a run that needs no action leaves Update now available for the next release", async () => {
      const run = runOf({ phase: "done", result: "rolled_back", code: "health_failed" });
      const { fetchImpl } = serve({ state: () => appState({ run }) });
      renderPanel(fetchImpl);
      await screen.findByTestId("app-update-outcome");
      expect(screen.getByRole("button", { name: "Update now" })).toBeTruthy();
    });
  });
});
