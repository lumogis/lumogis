// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the model notice in the shell. Core decides who gets `model_notice`.

import { focusManager, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ModelNotice, NO_MODEL_NOTICE_DISMISS_KEY } from "../../../src/components/shell/ModelNotice";
import { MODELS_QUERY_KEY } from "../../../src/api/models";
import { GPU_SETUP_DOCS_URL } from "../../../src/copy/docLinks";
import { discovery, makeWorld, modelsBody, renderInApp } from "../../features/models/modelsFixtures";
import { jsonResponse } from "../../helpers/jsonResponse";

beforeEach(() => localStorage.clear());
afterEach(() => cleanup());

function world(role: "admin" | "user", notice: "none" | "slow" | undefined) {
  return makeWorld(role, (url) => {
    if (url.endsWith("/api/v1/models")) return jsonResponse(200, modelsBody({ model_notice: notice }));
    if (url.includes("/api/v1/admin/ollama/discovery")) {
      return jsonResponse(200, discovery({ standard: { check_reason: "memory", memory_bytes: 16 * 2 ** 30 } }));
    }
    return null;
  });
}

const notice = () => screen.queryByRole("complementary", { name: "AI model" });

describe("ModelNotice", () => {
  it("tells a member whom to ask, without a link, and stays dismissed in this browser", async () => {
    renderInApp(<ModelNotice />, world("user", "none").fetchImpl);
    expect(await screen.findByText("No AI model yet")).toBeInTheDocument();
    expect(notice()).toHaveTextContent("Ask the person who looks after Lumogis to set one up.");
    expect(screen.queryByRole("link")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Dismiss" }));
    expect(notice()).toBeNull();
    expect(localStorage.getItem(NO_MODEL_NOTICE_DISMISS_KEY)).toBe("1");

    cleanup();
    const again = world("user", "none");
    renderInApp(<ModelNotice />, again.fetchImpl);
    await waitFor(() => expect(again.calls.some((c) => c.url.endsWith("/api/v1/models"))).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(notice()).toBeNull();
  });

  it("is shown again to someone who dismissed the former small-model notice", async () => {
    localStorage.setItem("lumogis:small-model-notice-dismissed", "1");
    renderInApp(<ModelNotice />, world("user", "none").fetchImpl);
    expect(await screen.findByText("No AI model yet")).toBeInTheDocument();
  });

  it("gives an admin the two ways on, with the AI models page and the card guide", async () => {
    renderInApp(<ModelNotice />, world("admin", "none").fetchImpl);
    expect(await screen.findByRole("link", { name: "Settings → AI models" })).toHaveAttribute(
      "href",
      "/settings/models",
    );
    expect(screen.getByRole("link", { name: "Graphics card guide" })).toHaveAttribute("href", GPU_SETUP_DOCS_URL);
    expect(notice()).toHaveTextContent(
      "Chat has nothing to answer with. Set up the standard model, or add an online AI key. A key alone isn't enough: online AI must also be allowed in Settings → Privacy.",
    );
    expect(screen.getByRole("link", { name: "Settings → Privacy" })).toHaveAttribute("href", "/settings/privacy");
    expect(notice()).not.toHaveTextContent("Ask the person");
  });

  it("shows nothing to a home with no notice", async () => {
    const w = world("admin", undefined);
    renderInApp(<ModelNotice />, w.fetchImpl);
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
    const w = world("user", "none");
    const reads = () => w.calls.filter((c) => c.url.endsWith("/api/v1/models")).length;
    renderInApp(
      <>
        <Probe />
        <ModelNotice />
      </>,
      w.fetchImpl,
    );
    await screen.findByText("No AI model yet");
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

  it("slow: a member gets nothing", async () => {
    const w = world("user", "slow");
    renderInApp(<ModelNotice />, w.fetchImpl);
    await waitFor(() => expect(w.calls.some((c) => c.url.endsWith("/api/v1/models"))).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(notice()).toBeNull();
  });

  it("slow: gives an admin the reason, and cannot be dismissed, even after 'none' was", async () => {
    localStorage.setItem(NO_MODEL_NOTICE_DISMISS_KEY, "1");
    renderInApp(<ModelNotice />, world("admin", "slow").fetchImpl);
    expect(await screen.findByText("Gemma 4 12B needs more than this computer has now")).toBeInTheDocument();
    await waitFor(() =>
      expect(notice()).toHaveTextContent(
        "The standard model needs 32 GB of memory. Lumogis can use 16 GB here. Answers can be very slow or fail.",
      ),
    );
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });
});
