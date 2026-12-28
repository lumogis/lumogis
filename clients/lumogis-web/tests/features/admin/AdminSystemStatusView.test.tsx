// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Admin system status — stack-status, backups, updates and the Data check section
// (LUM-423; the Ollama pull/delete and answer-ratings cases moved to
// tests/features/models/LocalModelsBlock.test.tsx and ModelsView.test.tsx with LUM-1061).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { AdminSystemStatusView } from "../../../src/features/admin/AdminSystemStatusView";
import { jsonResponse } from "../../helpers/jsonResponse";
import { kgStatus } from "../../helpers/knowledgeGraphStatus";
import { formatDateTime } from "../../../src/util/formatTimestamp";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

// LUM-886: this suite mounts a real AuthProvider; mark the device as already reconciled so the
// first-sign-in wipe does not remove the view's own queries.
beforeEach(() => {
  seedSignedInDevice("admin1");
});

const adminUser = { id: "admin1", email: "a@home.lan", role: "admin" as const };

function discoveryFixture(overrides: Record<string, unknown> = {}) {
  return {
    local: [],
    catalog: [],
    alias_map: { "llama3.2:3b": "llama" },
    embedding_model: "nomic-embed-text",
    default_model: "llama",
    ...overrides,
  };
}

function stackPayload(overrides: { ollama?: { name: string; size_bytes: number; modified_at: null; loaded: boolean }[] } = {}) {
  return {
    meta: {
      generated_at: "2026-06-01T12:00:00Z",
      cache_age_sec: 5,
      stack_control_reachable: true,
      overall_status: "ok" as const,
    },
    services: [
      {
        id: "postgres",
        display_name: "Postgres",
        state: "healthy" as const,
        runtime_kind: "docker_compose" as const,
        runtime_detail: { compose_state: "running" },
        message: null,
      },
    ],
    storage: [
      {
        mount_id: "host_root",
        path_label: "Host root partition",
        partition_id: "1",
        used_bytes: 50,
        total_bytes: 100,
        used_percent: 50,
        warn_threshold_percent: 80,
        status: "ok" as const,
      },
    ],
    ollama: overrides.ollama ?? [{ name: "llama3", size_bytes: 1000, modified_at: null, loaded: true }],
    warnings: [],
  };
}

function backupStatusPayload(overrides: Record<string, unknown> = {}) {
  return {
    enabled: true,
    backup_dir: "/workspace/backups",
    last_snapshot_id: "20260102-030000",
    last_success_at: "2026-01-02T03:00:00Z",
    age_hours: 2,
    stale: false,
    stale_threshold_hours: 24,
    total_bytes: 4096,
    stores: [
      { id: "postgres", present: true, skipped: false, skip_reason: null },
      { id: "qdrant", present: true, skipped: false, skip_reason: null },
      { id: "falkordb", present: false, skipped: true, skip_reason: "graph disabled" },
    ],
    last_verify_status: "ok",
    warnings: [],
    coverage: [],
    files_missing: null,
    ...overrides,
  };
}

function updateStatusPayload(overrides: Record<string, unknown> = {}) {
  return {
    current_version: "0.8.0",
    latest_version: "0.8.0",
    update_available: false,
    checked: true,
    checked_at: "2026-06-30T12:00:00Z",
    release_url: null as string | null,
    error: null as string | null,
    ...overrides,
  };
}

type FetchHandler = (input: RequestInfo, init?: RequestInit) => Promise<Response>;

function makeFetchImpl(
  handler: FetchHandler,
  options?: { defaultActiveJob?: boolean; defaultUpdateStatus?: boolean },
) {
  const defaultActive = options?.defaultActiveJob ?? true;
  const defaultUpdateStatus = options?.defaultUpdateStatus ?? true;
  const wrapped: FetchHandler = async (input, init) => {
    const u = String(input);
    if (defaultActive && u.includes("/api/v1/admin/ollama/pull/jobs/active")) {
      return jsonResponse(200, { job: null });
    }
    if (defaultActive && u.includes("/api/v1/admin/diagnostics/backup-status")) {
      return jsonResponse(200, backupStatusPayload());
    }
    const response = await handler(input, init);
    // LUM-1061: Data check is a section of this page; a test that does not care gets a clean check.
    if (response.status === 404 && u.endsWith("/api/v1/admin/integrity")) {
      return jsonResponse(200, {
        enabled: true,
        schedule: "30 4 * * *",
        running: false,
        last_run: null,
        open_counts: {},
        checksum_last_full_pass_at: null,
      });
    }
    if (response.status === 404 && u.includes("/api/v1/admin/integrity/findings")) {
      return jsonResponse(200, { findings: [], next_cursor: null });
    }
    // LUM-1047: the ratings card mounts on this page; a test that does not care gets empty answers.
    if (response.status === 404 && u.includes("/api/v1/admin/answer-ratings")) return jsonResponse(200, { models: [] });
    if (response.status === 404 && u.includes("/api/v1/models")) return jsonResponse(200, { models: [] });
    if (
      defaultUpdateStatus &&
      u.includes("/api/v1/admin/diagnostics/update-status") &&
      response.status === 404
    ) {
      return jsonResponse(200, updateStatusPayload());
    }
    return response;
  };
  return vi.fn(wrapped) as unknown as typeof fetch;
}

function renderView(fetchImpl: typeof fetch, withRouter = false) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl });
  const page = (
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      <AdminSystemStatusView />
    </AuthProvider>
  );
  // The Data check pointer is a router Link; most tests never reach it.
  const view = render(withRouter ? <MemoryRouter>{page}</MemoryRouter> : page);
  return { fetchImpl, ...view };
}

function standardAdminHandler(
  overrides: {
    stack?: ReturnType<typeof stackPayload>;
    discovery?: ReturnType<typeof discoveryFixture>;
    updateStatus?: ReturnType<typeof updateStatusPayload>;
    settings?: Record<string, unknown>;
    /** LUM-1088: the in-app update route's answer (404 when omitted, like an older Core). */
    appUpdate?: Record<string, unknown>;
    appRun?: Record<string, unknown> | null;
  } = {},
): FetchHandler {
  return async (input) => {
    const u = String(input);
    if (u.endsWith("/api/v1/admin/update") && overrides.appUpdate) return jsonResponse(200, overrides.appUpdate);
    if (u.endsWith("/api/v1/admin/update/run") && overrides.appUpdate) {
      return jsonResponse(200, { run: overrides.appRun ?? null });
    }
    if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
    if (u.includes("/api/v1/admin/diagnostics/stack-status")) {
      return jsonResponse(200, overrides.stack ?? stackPayload());
    }
    if (u.endsWith("/settings")) {
      return jsonResponse(
        200,
        overrides.settings ?? {
          reranker_enabled: false,
          reranker_backend_live: "none",
          reranker_pending_restart: false,
        },
      );
    }
    if (u.includes("/api/v1/admin/ollama/discovery")) {
      return jsonResponse(200, overrides.discovery ?? discoveryFixture());
    }
    if (u.includes("/api/v1/admin/diagnostics/update-status")) {
      return jsonResponse(200, overrides.updateStatus ?? updateStatusPayload());
    }
    return jsonResponse(404, { detail: "not found" });
  };
}

describe("AdminSystemStatusView", () => {
  let originalFetch: typeof fetch;

  beforeEach(() => {
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("shows stale DR backup warning when backup-status reports stale", async () => {
    const fetchImpl = makeFetchImpl(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/api/v1/admin/diagnostics/stack-status")) return jsonResponse(200, stackPayload());
      if (u.includes("/api/v1/admin/diagnostics/backup-status")) {
        return jsonResponse(
          200,
          backupStatusPayload({
            stale: true,
            age_hours: 30,
            warnings: [{ code: "backup_stale", message: "Last verified backup is 30.0h old (threshold 24h)" }],
          }),
        );
      }
      if (u.includes("/api/v1/admin/ollama/discovery")) return jsonResponse(200, discoveryFixture());
      return jsonResponse(404, { detail: "not found" });
    }, { defaultActiveJob: false });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText("Backups")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("30.0h old");
  });

  // ── LUM-892: what the backup covers, and files missing from disk ──────────

  function backupFetch(
    payload: Record<string, unknown>,
    omitKeys: string[] = [],
    openFindings = 0,
  ) {
    const body = backupStatusPayload(payload) as Record<string, unknown>;
    const integrityBody = {
      enabled: true,
      schedule: "30 4 * * *",
      running: false,
      last_run: null,
      open_counts: {
        file_untracked: openFindings,
        file_missing: 0,
        document_no_vectors: 0,
        vectors_orphaned: 0,
        checksum_mismatch: 0,
      },
      checksum_last_full_pass_at: null,
    };
    for (const k of omitKeys) delete body[k];
    const fetchImpl = makeFetchImpl(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/api/v1/admin/diagnostics/stack-status")) return jsonResponse(200, stackPayload());
      if (u.includes("/api/v1/admin/diagnostics/backup-status")) return jsonResponse(200, body);
      if (u.includes("/api/v1/admin/ollama/discovery")) return jsonResponse(200, discoveryFixture());
      if (u.endsWith("/api/v1/admin/integrity")) return jsonResponse(200, integrityBody);
      return jsonResponse(404, { detail: "not found" });
    }, { defaultActiveJob: false });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl, openFindings > 0);
  }

  it("lists what the backup covers and what it does not, with notes", async () => {
    backupFetch({
      coverage: [
        { id: "database", label: "Database", covered: true, note: null },
        { id: "uploads", label: "Uploaded documents", covered: true, note: null },
        {
          id: "env_file",
          label: "The .env settings file",
          covered: false,
          note: "holds the key that decrypts saved passwords; keep a copy somewhere safe",
        },
      ],
      stores: [
        { id: "postgres", present: true, skipped: false, skip_reason: null },
        { id: "files", present: true, skipped: false, skip_reason: null, file_count: 12, bytes: 99 },
      ],
    });

    expect(await screen.findByRole("heading", { name: "Covered", level: 3 })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Not covered", level: 3 })).toBeTruthy();
    expect(screen.getByText("Uploaded documents")).toBeTruthy();
    expect(
      screen.getByText(
        "The .env settings file — holds the key that decrypts saved passwords; keep a copy somewhere safe",
      ),
    ).toBeTruthy();
    expect(screen.getByText(/files \(12 files\)/)).toBeTruthy();
  });

  it("shows every backup warning, so a stale warning cannot hide missing files", async () => {
    backupFetch({
      stale: true,
      age_hours: 30,
      warnings: [
        { code: "backup_stale", message: "Last verified backup is 30.0h old (threshold 24h)" },
        {
          code: "backup_files_missing",
          message: "3 uploaded documents or capture files are not on disk (uploads 2, captures 1).",
        },
      ],
    });

    expect(await screen.findByText("Backups")).toBeTruthy();
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("30.0h old");
    expect(alert.textContent).toContain("3 uploaded documents or capture files are not on disk");
  });

  it("renders no coverage lists when coverage is empty", async () => {
    backupFetch({ coverage: [] });
    expect(await screen.findByText("Backups")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Covered", level: 3 })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Not covered", level: 3 })).toBeNull();
  });

  it("does not crash when an older Core omits coverage and files_missing entirely", async () => {
    backupFetch({}, ["coverage", "files_missing"]);
    expect(await screen.findByText("Backups")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Covered", level: 3 })).toBeNull();
    expect(screen.getByText(/Stores:/)).toBeTruthy();
  });

  it("lists the data folders and spells out a problem (LUM-970)", async () => {
    backupFetch({
      data_folders: [
        {
          id: "workspace",
          label: "Workspace",
          path: "/workspace",
          status: "ok",
          detail: "marked at this start-up",
          host_hint: "WORKSPACE_HOST_DIR",
        },
        {
          id: "backups",
          label: "Backups",
          path: "/workspace/backups",
          status: "missing",
          detail: "its marker file .lumogis-folder is gone",
          host_hint: "BACKUP_HOST_DIR",
        },
      ],
    });
    const list = await screen.findByTestId("data-folders");
    expect(list.textContent).toContain("Workspace (/workspace): in place — marked at this start-up");
    expect(list.textContent).toContain("marker file missing, Lumogis would not start");
    expect(list.textContent).toContain("its marker file .lumogis-folder is gone");
    expect(list.textContent).toContain("Set by BACKUP_HOST_DIR.");
  });

  it("points to Data check when things are out of step, and says nothing when they agree", async () => {
    backupFetch({}, [], 3);
    const pointer = await screen.findByTestId("integrity-pointer");
    expect(pointer.textContent).toBe("3 things are out of step. Go to Data check");
    expect(pointer.querySelector("a")?.getAttribute("href")).toBe("#data-check");
  });

  it("shows no Data check pointer when nothing is out of step", async () => {
    backupFetch({}, [], 0);
    expect(await screen.findByText("Backups")).toBeTruthy();
    expect(screen.queryByTestId("integrity-pointer")).toBeNull();
  });

  it("renders no data folder list when an older Core omits it", async () => {
    backupFetch({}, ["data_folders"]);
    expect(await screen.findByText("Backups")).toBeTruthy();
    expect(screen.queryByTestId("data-folders")).toBeNull();
  });

  it("shows update available alert with release link", async () => {
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: true,
          update_available: true,
          current_version: "0.7.0",
          latest_version: "0.8.0",
          release_url: "https://github.com/lumogis/lumogis/releases/tag/0.8.0",
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/0\.7\.0/);
    expect(alert.textContent).toMatch(/0\.8\.0/);
    expect(screen.getByRole("link", { name: "Release notes" }).getAttribute("href")).toBe(
      "https://github.com/lumogis/lumogis/releases/tag/0.8.0",
    );
    // No answer from the update route (an older Core): the host command stays, as before.
    expect(screen.getByText(/make update/i)).toBeTruthy();
    expect(screen.getByText(/Ask whoever runs the server to update it/)).toBeTruthy();
  });

  it("WEB-004: a javascript: release address is never a link", async () => {
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: true,
          update_available: true,
          current_version: "0.7.0",
          latest_version: "0.8.0",
          release_url: "javascript:alert(1)",
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect((await screen.findByRole("alert")).textContent).toMatch(/0\.8\.0/);
    expect(screen.queryByRole("link", { name: "Release notes" })).toBeNull();
  });

  // ── LUM-1088: in-app update inside the Software updates card ───────────────

  describe("in-app update", () => {
    const available = updateStatusPayload({
      checked: true,
      update_available: true,
      current_version: "0.7.0",
      latest_version: "0.8.0",
      release_url: "https://github.com/lumogis/lumogis/releases/tag/0.8.0",
    });
    const canUpdate = {
      current_version: "0.7.0",
      latest_version: "0.8.0",
      release_url: "https://github.com/lumogis/lumogis/releases/tag/0.8.0",
      notes_markdown: "Better things.",
      notes_truncated: false,
      can_update: true,
      refusal: null,
      run: null,
    };
    const run = {
      run_id: "9f2c4e1a7b3d5f60",
      phase: "downloading",
      result: null,
      code: null,
      target_version: "0.8.0",
      started_at: "2026-12-16T21:45:00Z",
      derived: false,
    };

    beforeEach(() => {
      localStorage.clear();
      seedSignedInDevice("admin1");
    });

    it("a Release install shows notes and Update now, and no host command", async () => {
      const fetchImpl = makeFetchImpl(standardAdminHandler({ updateStatus: available, appUpdate: canUpdate }));
      globalThis.fetch = fetchImpl;
      renderView(fetchImpl);
      expect(await screen.findByRole("button", { name: "Update now" })).toBeTruthy();
      expect(screen.getByText("Better things.")).toBeTruthy();
      expect(screen.queryByText(/make update/i)).toBeNull();
      expect(screen.queryByText(/Ask whoever runs the server to update it/)).toBeNull();
    });

    it("a source checkout keeps the host command and gets the refusal copy", async () => {
      const fetchImpl = makeFetchImpl(
        standardAdminHandler({
          updateStatus: available,
          appUpdate: { ...canUpdate, can_update: false, refusal: { code: "checkout", manual_steps: [] } },
        }),
      );
      globalThis.fetch = fetchImpl;
      renderView(fetchImpl);
      expect(await screen.findByTestId("app-update-refusal")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Update now" })).toBeNull();
      expect(screen.getByText(/Update on the host with/)).toBeTruthy();
    });

    it("dismissing the notice never hides Update now", async () => {
      const fetchImpl = makeFetchImpl(standardAdminHandler({ updateStatus: available, appUpdate: canUpdate }));
      globalThis.fetch = fetchImpl;
      const user = userEvent.setup();
      renderView(fetchImpl);
      await user.click(
        await screen.findByRole("button", { name: "Dismiss update notification for version 0.8.0" }),
      );
      expect(screen.queryByRole("link", { name: "Release notes" })).toBeNull();
      expect(screen.getByRole("button", { name: "Update now" })).toBeTruthy();
    });

    it("a run in progress shows even when the check says up to date", async () => {
      const fetchImpl = makeFetchImpl(
        standardAdminHandler({
          updateStatus: updateStatusPayload({ current_version: "0.8.0", latest_version: "0.8.0" }),
          appUpdate: { ...canUpdate, current_version: "0.8.0", can_update: false, run },
          appRun: run,
        }),
      );
      globalThis.fetch = fetchImpl;
      renderView(fetchImpl);
      expect((await screen.findByTestId("app-update-progress")).textContent).toContain("Updating to 0.8.0");
      expect(screen.getByText(/Running the latest release/)).toBeTruthy();
    });

    it("a finished run is still shown after the check says up to date", async () => {
      const done = { ...run, phase: "done", result: "succeeded" };
      const fetchImpl = makeFetchImpl(
        standardAdminHandler({
          updateStatus: updateStatusPayload({ current_version: "0.8.0", latest_version: "0.8.0" }),
          appUpdate: { ...canUpdate, current_version: "0.8.0", can_update: false, run: done },
          appRun: done,
        }),
      );
      globalThis.fetch = fetchImpl;
      renderView(fetchImpl);
      expect(await screen.findByText("Updated to 0.8.0.")).toBeTruthy();
    });
  });

  it("shows up to date informational state", async () => {
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: true,
          update_available: false,
          current_version: "0.8.0",
          latest_version: "0.8.0",
          checked_at: "2026-06-30T12:00:00Z",
          error: null,
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText(/latest release/i)).toBeTruthy();
    expect(screen.getByText(/0\.8\.0/)).toBeTruthy();
    expect(screen.getByText(/Last checked: 30 Jun 2026, /)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("fail-soft when check disabled", async () => {
    const disabledError = "update check disabled (LUMOGIS_UPDATE_CHECK_ENABLED=0)";
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: false,
          error: disabledError,
          current_version: "0.8.0",
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText(disabledError)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  describe("update dismissal", () => {
    beforeEach(() => {
      localStorage.clear();
      seedSignedInDevice("admin1");
    });

    it("dismiss hides alert until newer version", async () => {
      let updatePayload = updateStatusPayload({
        checked: true,
        update_available: true,
        current_version: "0.7.0",
        latest_version: "0.8.0",
        release_url: "https://github.com/lumogis/lumogis/releases/tag/0.8.0",
      });

      const fetchImpl = makeFetchImpl(async (input) => {
        const u = String(input);
        if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
        if (u.includes("/api/v1/admin/diagnostics/stack-status")) return jsonResponse(200, stackPayload());
        if (u.includes("/api/v1/admin/ollama/discovery")) return jsonResponse(200, discoveryFixture());
        if (u.includes("/api/v1/admin/diagnostics/update-status")) {
          return jsonResponse(200, updatePayload);
        }
        return jsonResponse(404, { detail: "not found" });
      });
      globalThis.fetch = fetchImpl;

      const user = userEvent.setup();
      const { unmount, rerender } = renderView(fetchImpl);

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/0\.8\.0/);

      await user.click(
        screen.getByRole("button", { name: "Dismiss update notification for version 0.8.0" }),
      );
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByText("Software updates")).toBeTruthy();

      rerender(
        <AuthProvider
          client={new ApiClient({ tokens: new AccessTokenStore(), fetchImpl })}
          tokens={new AccessTokenStore()}
          skipRefreshOnMount
        >
          <AdminSystemStatusView />
        </AuthProvider>,
      );
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByText("Software updates")).toBeTruthy();

      updatePayload = {
        ...updatePayload,
        latest_version: "0.8.1",
        release_url: "https://github.com/lumogis/lumogis/releases/tag/0.8.1",
      };
      unmount();
      renderView(fetchImpl);

      const alertNew = await screen.findByRole("alert");
      expect(alertNew.textContent).toMatch(/0\.8\.1/);

      await user.click(
        screen.getByRole("button", { name: "Dismiss update notification for version 0.8.1" }),
      );
      expect(localStorage.getItem("lumogis.admin.updateDismissedVersion")).toBe("0.8.1");
    });
  });

  it("missing tag_name is informational", async () => {
    const tagError = "latest release has no tag_name";
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: false,
          error: tagError,
          current_version: "0.8.0",
          checked_at: "2026-06-30T12:00:00Z",
          latest_version: null,
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText(tagError)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("update-status fetch error", async () => {
    const fetchImpl = makeFetchImpl(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/api/v1/admin/diagnostics/stack-status")) return jsonResponse(200, stackPayload());
      if (u.includes("/api/v1/admin/ollama/discovery")) return jsonResponse(200, discoveryFixture());
      if (u.includes("/api/v1/admin/diagnostics/update-status")) {
        return jsonResponse(500, { detail: "server error" });
      }
      return jsonResponse(404, { detail: "not found" });
    });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText("Software update status unavailable.")).toBeTruthy();
  });

  it("LUM-1080: asks for update status without waiting for stack-status; no card while stack-status failed", async () => {
    const fetchImpl = makeFetchImpl(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      if (u.includes("/api/v1/admin/diagnostics/stack-status")) return jsonResponse(500, { detail: "server error" });
      if (u.includes("/api/v1/admin/diagnostics/update-status")) {
        return jsonResponse(200, updateStatusPayload({ latest_version: "0.9.0", update_available: true }));
      }
      return jsonResponse(404, { detail: "not found" });
    });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText(/couldn't load the system status|server error/i)).toBeTruthy();
    const updateCalls = () =>
      (fetchImpl as unknown as ReturnType<typeof vi.fn>).mock.calls.filter((c) =>
        String(c[0]).includes("/api/v1/admin/diagnostics/update-status"),
      );
    await vi.waitFor(() => expect(updateCalls()).toHaveLength(1));
    expect(screen.queryByText("Software updates")).toBeNull();
  });

  it("version comparison error is informational", async () => {
    const compareError = "could not compare versions (non-PEP440 tag)";
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        updateStatus: updateStatusPayload({
          checked: true,
          update_available: false,
          error: compareError,
          latest_version: "vNext",
          current_version: "0.8.0",
        }),
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    await screen.findByText("Software updates");
    const updateSection = screen.getByRole("heading", { name: "Software updates" }).closest("[data-slot=card]");
    expect(updateSection?.textContent).toContain(compareError);
    expect(updateSection?.textContent).toContain("vNext");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows reranker active chip when live backend is bge and not pending", async () => {
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        settings: {
          reranker_enabled: true,
          reranker_backend_live: "bge",
          reranker_pending_restart: false,
        },
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByTestId("reranker-active-chip")).toBeTruthy();
    expect(screen.getByTestId("reranker-active-chip").textContent).toMatch(/Reranker active/i);
  });

  it("hides reranker chip when desired on but live backend is still off", async () => {
    const fetchImpl = makeFetchImpl(
      standardAdminHandler({
        settings: {
          reranker_enabled: true,
          reranker_backend_live: "none",
          reranker_pending_restart: true,
        },
      }),
    );
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    await screen.findByText(/Everything is running/);
    expect(screen.queryByTestId("reranker-active-chip")).toBeNull();
  });

  // LUM-989 — the knowledge-graph offer line sits in System status, once, for admins.
  it("shows the knowledge-graph offer line when the server says Turn on is available", async () => {
    const base = standardAdminHandler();
    const fetchImpl = makeFetchImpl(async (input, init) => {
      if (String(input).includes("/api/v1/admin/knowledge-graph")) {
        return jsonResponse(200, kgStatus("off", { install: "release" }));
      }
      return base(input, init);
    });
    globalThis.fetch = fetchImpl;
    const store = new AccessTokenStore();
    const client = new ApiClient({ tokens: store, fetchImpl });
    render(
      <MemoryRouter>
        <AuthProvider client={client} tokens={store} skipRefreshOnMount>
          <AdminSystemStatusView />
        </AuthProvider>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("graph-offer-line")).toBeTruthy();
    expect(screen.getAllByTestId("graph-offer-line")).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Open Knowledge graph" }).getAttribute("href")).toBe(
      "/settings/knowledge-graph",
    );
  });

  it("shows no offer line on a checkout", async () => {
    const base = standardAdminHandler();
    const fetchImpl = makeFetchImpl(async (input, init) => {
      if (String(input).includes("/api/v1/admin/knowledge-graph")) {
        return jsonResponse(200, kgStatus("off", { install: "checkout" }));
      }
      return base(input, init);
    });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);
    await screen.findByText(/Everything is running/);
    expect(screen.queryByTestId("graph-offer-line")).toBeNull();
  });

  // ── LUM-993 Pass 6: plain words first, developer rows in Details ──────────

  it("summarises in one plain line, naming the services that need attention", async () => {
    const stack = stackPayload();
    stack.meta.overall_status = "degraded" as never;
    stack.services[0].state = "down" as never;
    const fetchImpl = makeFetchImpl(standardAdminHandler({ stack }));
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText(/some parts need attention: Postgres\./)).toBeTruthy();
    expect(screen.getByText("Not running")).toBeTruthy();
  });

  it("shows each service as a row with a status badge, no raw state or runtime kind in the main view", async () => {
    const fetchImpl = makeFetchImpl(standardAdminHandler());
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByText("Running")).toBeTruthy();
    expect(screen.queryByText("healthy")).toBeNull();
    expect(screen.queryByText("docker_compose")).toBeNull();
  });

  it("keeps shell commands and raw detail in the collapsed Details, not the main view", async () => {
    backupFetch({});
    const trigger = await screen.findByRole("button", { name: "Details" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    const make = screen.getByText(/make backup/);
    // Mounted but inside the collapsed region.
    expect(make.closest("[data-slot=collapsible-content]")).toBeTruthy();
    // The main view says the last backup in a plain date.
    expect(await screen.findByText("Last backup")).toBeTruthy();
    expect(screen.getByText(formatDateTime("2026-01-02T03:00:00Z"))).toBeTruthy();
  });

  it("shows an error state with a retry when the status cannot load", async () => {
    const fetchImpl = makeFetchImpl(async (input) => {
      const u = String(input);
      if (u.includes("/api/v1/auth/me")) return jsonResponse(200, adminUser);
      return jsonResponse(500, { detail: "boom" });
    });
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    expect(await screen.findByRole("button", { name: /try again/i })).toBeTruthy();
  });

  it("shows the search index line in plain words, and leaves other warnings in Details", async () => {
    const stack = stackPayload();
    stack.warnings = [
      { code: "search_index_waiting", message: "The search index will be renewed once the update or model download has finished." },
      { code: "ollama_unreachable", message: "Ollama did not answer." },
    ] as never;
    const fetchImpl = makeFetchImpl(standardAdminHandler({ stack }));
    globalThis.fetch = fetchImpl;
    renderView(fetchImpl);

    const line = await screen.findByText("The search index will be renewed once the update or model download has finished.");
    expect(line.closest("[data-slot=collapsible-content]")).toBeNull();
    expect(screen.queryByText("search_index_waiting")).toBeNull();
    expect(screen.getByText("ollama_unreachable").closest("[data-slot=collapsible-content]")).toBeTruthy();
    expect(screen.getAllByText(/search index will be renewed/)).toHaveLength(1);
  });
});
