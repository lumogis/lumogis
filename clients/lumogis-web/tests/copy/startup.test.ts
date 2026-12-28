// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1058 — the starting page's words and the 150 s threshold, pinned so a change is deliberate.

import { describe, expect, it } from "vitest";

import { STARTING_STALLED_MS } from "../../src/auth/AuthProvider";
import { DOCS_BASE } from "../../src/copy/docLinks";
import { STARTUP_COPY, STARTUP_HELP_URL } from "../../src/copy/startup";

describe("starting page copy", () => {
  it("B6 links the troubleshooting section for a data folder that does not look right", () => {
    expect(STARTUP_HELP_URL).toBe(
      `${DOCS_BASE}docs/guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right`,
    );
  });

  it("B6 keeps the old waiting text byte for byte", () => {
    expect(STARTUP_COPY.starting).toBe("Lumogis is still starting. This page will continue on its own.");
  });

  it("B6 names the service in the log command once, and where to run it", () => {
    expect(STARTUP_COPY.logCommand.split("orchestrator")).toHaveLength(2);
    expect(STARTUP_COPY.logIntro).toContain("folder you installed it in");
  });

  it("B6 stalls at 150 s", () => {
    expect(STARTING_STALLED_MS).toBe(150_000);
  });
});
