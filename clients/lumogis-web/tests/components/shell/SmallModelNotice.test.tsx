// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the model notice in the shell. Core decides who gets `model_notice`.

import { focusManager, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  SMALL_MODEL_NOTICE_DISMISS_KEY,
  SmallModelNotice,
} from "../../../src/components/shell/SmallModelNotice";
import { MODELS_QUERY_KEY } from "../../../src/api/models";
import { discovery, makeWorld, modelsBody, renderInApp } from "../../features/models/modelsFixtures";
import { jsonResponse } from "../../helpers/jsonResponse";

beforeEach(() => localStorage.clear());
afterEach(() => cleanup());

function world(role: "admin" | "user", notice: "small" | "slow" | undefined) {
  return makeWorld(role, (url) => {
    if (url.endsWith("/api/v1/models")) return jsonResponse(200, modelsBody({ model_notice: notice }));
    if (url.includes("/api/v1/admin/ollama/discovery")) {
      return jsonResponse(200, discovery({ standard: { check_reason: "memory", memory_bytes: 16 * 2 ** 30 } }));
    }
    return null;
  });
}

const notice = () => screen.queryByRole("complementary", { name: "AI model" });

describe("SmallModelNotice", () => {
  it("tells a member, without a link, and stays dismissed in this browser", async () => {
    renderInApp(<SmallModelNotice />, world("user", "small").fetchImpl);
    expect(await screen.findByText("This Lumogis runs on a small AI model")).toBeInTheDocument();
    expect(notice()).toHaveTextContent(
      "Its answers will often be wrong, so check anything that matters. Speakers and multi-step tasks stay off.",
    );
    expect(screen.queryByRole("link")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Dismiss" }));
    expect(notice()).toBeNull();
    expect(localStorage.getItem(SMALL_MODEL_NOTICE_DISMISS_KEY)).toBe("1");

    cleanup();
    const again = world("user", "small");
    renderInApp(<SmallModelNotice />, again.fetchImpl);
    await waitFor(() => expect(again.calls.some((c) => c.url.endsWith("/api/v1/models"))).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(notice()).toBeNull();
  });

  it("gives an admin the link to the AI models page", async () => {
    renderInApp(<SmallModelNotice />, world("admin", "small").fetchImpl);
    expect(await screen.findByRole("link", { name: "See what this computer needs" })).toHaveAttribute(
      "href",
      "/settings/models",
    );
  });

  it("shows nothing to a home with no notice (an existing home)", async () => {
    const w = world("admin", undefined);
    renderInApp(<SmallModelNotice />, w.fetchImpl);
    await waitFor(() => expect(w.calls.some((c) => c.url.endsWith("/api/v1/models"))).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(notice()).toBeNull();
    expect(w.calls.some((c) => c.url.includes("/discovery"))).toBe(false);
  });

  it("asks again after a model switch, not each time the window gets the focus", async () => {
    let queryClient!: QueryClient;
    function Probe(): null {
      queryClient = useQueryClient();
      return null;
    }
    const w = world("user", "small");
    const reads = () => w.calls.filter((c) => c.url.endsWith("/api/v1/models")).length;
    renderInApp(
      <>
        <Probe />
        <SmallModelNotice />
      </>,
      w.fetchImpl,
    );
    await screen.findByText("This Lumogis runs on a small AI model");
    const before = reads();
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(reads()).toBe(before);
    await act(() => queryClient.invalidateQueries({ queryKey: MODELS_QUERY_KEY }));
    expect(reads()).toBe(before + 1);
    focusManager.setFocused(undefined);
  });

  it("slow: gives an admin the reason, and cannot be dismissed, even after 'small' was", async () => {
    localStorage.setItem(SMALL_MODEL_NOTICE_DISMISS_KEY, "1");
    renderInApp(<SmallModelNotice />, world("admin", "slow").fetchImpl);
    expect(await screen.findByText("Gemma 4 12B needs more than this computer has now")).toBeInTheDocument();
    await waitFor(() =>
      expect(notice()).toHaveTextContent(
        "The standard model needs 32 GB of memory. Lumogis can use 16 GB here. Answers can be very slow or fail.",
      ),
    );
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });
});
