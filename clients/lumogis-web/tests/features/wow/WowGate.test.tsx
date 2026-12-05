// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { GENERAL_STARTERS } from "../../../src/copy/starters";
import { GUIDED_PROMPTS } from "../../../src/features/wow/guidedPrompts";
import { WowGate } from "../../../src/features/wow/WowGate";
import userEvent from "@testing-library/user-event";

const mockUseWowState = vi.fn();

vi.mock("../../../src/features/wow/useWowState", () => ({
  useWowState: (...args: unknown[]) => mockUseWowState(...args),
}));

function readyState(overrides: Record<string, unknown> = {}) {
  return {
    query: {
      status: "success" as const,
      data: {
        entities_ready: true,
        top_entities: [
          {
            entity_id: "e1",
            name: "Alice",
            entity_type: "Person",
            mention_count: 2,
            scope: "personal" as const,
          },
        ],
        wow_dismissed_at: null,
        onboarding_completed_at: "2026-01-01T00:00:00Z",
        ...overrides,
      },
    },
    dismissWow: vi.fn(),
    dismissError: null,
    isDismissing: false,
  };
}

function renderGate(props: { libraryEmpty?: boolean; onPrefillComposer?: (t: string, o?: unknown) => void } = {}) {
  const tokens = new AccessTokenStore();
  tokens.set("tok");
  const client = new ApiClient({
    tokens,
    fetchImpl: vi.fn(async () => new Response("{}")) as unknown as typeof fetch,
  });
  return render(
    <AuthProvider client={client} tokens={tokens} skipRefreshOnMount>
      <MemoryRouter>
        <WowGate libraryEmpty={props.libraryEmpty} onPrefillComposer={props.onPrefillComposer ?? vi.fn()} />
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe("WowGate", () => {
  beforeEach(() => {
    mockUseWowState.mockReset();
  });

  it("does not render cards when wow_dismissed_at is set", () => {
    mockUseWowState.mockReturnValue(
      readyState({ wow_dismissed_at: "2026-06-01T00:00:00Z" }),
    );
    renderGate();
    expect(screen.queryByTestId("wow-gate")).toBeNull();
  });

  it("does not render cards when onboarding_completed_at is null", () => {
    mockUseWowState.mockReturnValue(
      readyState({ onboarding_completed_at: null }),
    );
    renderGate();
    expect(screen.queryByTestId("wow-gate")).toBeNull();
  });

  it("renders guided and discovery cards when eligible", () => {
    mockUseWowState.mockReturnValue(readyState());
    renderGate();
    expect(screen.getByTestId("wow-gate")).toBeInTheDocument();
    expect(screen.getByTestId("wow-guided-card")).toBeInTheDocument();
    expect(screen.getByTestId("wow-discovery-card")).toBeInTheDocument();
  });

  // LUM-1009 D15: chips always, with or without documents.
  it("shows the general starters when entities are not ready yet", () => {
    mockUseWowState.mockReturnValue(readyState({ entities_ready: false }));
    renderGate();
    for (const prompt of GENERAL_STARTERS) {
      expect(screen.getByRole("button", { name: prompt })).toBeInTheDocument();
    }
    expect(screen.queryByTestId("wow-discovery-card")).toBeNull();
  });

  it("shows the document prompts and the entity card when entities are ready and the library is not empty", () => {
    mockUseWowState.mockReturnValue(readyState());
    renderGate({ libraryEmpty: false });
    for (const prompt of GUIDED_PROMPTS) {
      expect(screen.getByRole("button", { name: prompt })).toBeInTheDocument();
    }
    expect(screen.getByTestId("wow-discovery-card")).toBeInTheDocument();
  });

  it("an empty library gets the general starters even with entities ready, and no entity card", () => {
    mockUseWowState.mockReturnValue(readyState());
    renderGate({ libraryEmpty: true });
    expect(screen.getByRole("button", { name: GENERAL_STARTERS[0] })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: GUIDED_PROMPTS[0] })).toBeNull();
    expect(screen.queryByTestId("wow-discovery-card")).toBeNull();
  });

  it("a general starter does not use up the dismissal; a document prompt does", async () => {
    const user = userEvent.setup();
    const prefill = vi.fn();
    mockUseWowState.mockReturnValue(readyState({ entities_ready: false }));
    const first = renderGate({ onPrefillComposer: prefill });
    await user.click(screen.getByRole("button", { name: GENERAL_STARTERS[0] }));
    expect(prefill).toHaveBeenCalledWith(GENERAL_STARTERS[0], { wowDismissOnSend: false });
    first.unmount();

    mockUseWowState.mockReturnValue(readyState());
    renderGate({ onPrefillComposer: prefill });
    await user.click(screen.getByRole("button", { name: GUIDED_PROMPTS[0] }));
    expect(prefill).toHaveBeenLastCalledWith(GUIDED_PROMPTS[0], { wowDismissOnSend: true });
  });
});
