// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-878 — where an answer was made, in Lumogis Web: the stream parser reads the route from
// the first chunk (replayed from a chunk the real route sent, recorded by
// orchestrator/tests/test_chat_route_api.py), the icon and its words, the "More actions"
// text, "Ask online", Auto in the picker and the Settings row. The route itself is decided on
// the server; nothing here recomputes it.

import { render as rtlRender, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { ChatRoute } from "../../../src/api/chat";
import type { MeShellState } from "../../../src/api/meShell";
import type { ModelDescriptor } from "../../../src/api/models";
import { routeIconLabel, routeText } from "../../../src/features/chat/answerMeta";
import { consumeChatStream, isChatRoute } from "../../../src/features/chat/ChatStream";
import { buildChatTurnBody } from "../../../src/features/chat/chatTurn";
import { MessageActions } from "../../../src/features/chat/MessageActions";
import { ModelChip } from "../../../src/features/chat/ModelChip";
import { RouteIcon } from "../../../src/features/chat/RouteIcon";
import { rowValueFor } from "../../../src/features/settings/useSettingsRowValues";
import firstChunk from "../../fixtures/chat-route-first-chunk.json";

const render = (ui: ReactElement) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>);

const AUTO = { id: "auto", label: "Auto", is_local: false, enabled: true, provider: "lumogis", accepts_images: true } as ModelDescriptor;
const LLAMA = { id: "llama", label: "Llama 3.2", is_local: true, enabled: true, provider: "ollama", accepts_images: true } as ModelDescriptor;
const CLAUDE = { id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic", accepts_images: true } as ModelDescriptor;
const CATALOG = [AUTO, LLAMA, CLAUDE];

const LOCAL: ChatRoute = { path: "local", auto: true, model: "llama", reasons: ["local_first"], kept_local_sent: false };
const SENT: ChatRoute = { path: "cloud", auto: false, model: "claude", reasons: ["named_model"], kept_local_sent: true };

function streamOf(...payloads: object[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(c) {
      for (const p of payloads) c.enqueue(enc.encode(`data: ${JSON.stringify(p)}\n\n`));
      c.enqueue(enc.encode("data: [DONE]\n\n"));
      c.close();
    },
  });
}

describe("the route on the stream", () => {
  it("reads lumogis.route from the first chunk the real route sends", async () => {
    const onRoute = vi.fn();
    await consumeChatStream(streamOf(firstChunk), { onDelta: () => {}, onRoute });
    expect(onRoute).toHaveBeenCalledTimes(1);
    expect(onRoute).toHaveBeenCalledWith({
      path: "local",
      auto: true,
      model: "llama",
      reasons: ["too_long_for_local", "kept_local:email"],
      kept_local_sent: false,
    });
  });

  it("ignores a route it cannot show", () => {
    expect(isChatRoute({ ...LOCAL, path: "later" })).toBe(false);
    expect(isChatRoute({ ...LOCAL, path: "cleaned", hidden_items: 4 })).toBe(true); // LUM-1127
    expect(isChatRoute({ ...LOCAL, reasons: [1] })).toBe(false);
    expect(isChatRoute(null)).toBe(false);
    expect(isChatRoute(LOCAL)).toBe(true);
  });

  it("Ask online sends Auto with route_hint, and only then", () => {
    const base = { model: "auto", messages: [], conversationId: "c", userMessageId: "u", afterMessageId: "a" };
    expect(buildChatTurnBody({ ...base, routeHint: "cloud" }).route_hint).toBe("cloud");
    expect("route_hint" in buildChatTurnBody(base)).toBe(false);
  });
});

describe("the icon and its words", () => {
  it("a house for this computer, a cloud for online, a warning when something kept local went online", () => {
    const { rerender } = rtlRender(<RouteIcon route={LOCAL} />);
    expect(screen.getByRole("img", { name: "Answered on this computer" }).dataset.path).toBe("local");
    rerender(<RouteIcon route={{ ...SENT, kept_local_sent: false }} />);
    expect(screen.getByRole("img", { name: "Answered online" }).dataset.warning).toBe("false");
    rerender(<RouteIcon route={SENT} />);
    const icon = screen.getByRole("img", { name: "Answered online, with something Auto keeps on this computer" });
    expect(icon.dataset.warning).toBe("true");
    expect(routeIconLabel(LOCAL)).toBe("Answered on this computer");
  });

  it("an approved text is online, with names and numbers hidden (LUM-1127)", () => {
    const cleaned: ChatRoute = { ...SENT, path: "cleaned", kept_local_sent: false, reasons: ["approved_cleaned"], hidden_items: 4 };
    expect(routeText(cleaned, CATALOG)).toEqual({
      where: "Answered online, names and numbers hidden · Claude",
      reason: "You read the text and sent it.",
    });
    expect(routeIconLabel(cleaned)).toBe("Answered online, names and numbers hidden");
  });

  it("the menu names the place and the model, then the last reason", () => {
    expect(routeText(LOCAL, CATALOG)).toEqual({
      where: "Answered on this computer · Llama 3.2",
      reason: "Auto starts on this computer.",
    });
    expect(routeText({ ...LOCAL, reasons: ["too_long_for_local", "kept_local:email"] }, CATALOG).reason).toBe(
      "It used an email, which Auto keeps on this computer.",
    );
    expect(routeText(SENT, CATALOG).where).toBe("Answered online · Claude");
    // A reopened answer has no reasons; an unknown model shows its id; an unknown code nothing.
    expect(routeText({ ...LOCAL, reasons: [] }, [])).toEqual({ where: "Answered on this computer · llama", reason: null });
    expect(routeText({ ...LOCAL, reasons: ["something_new"] }, CATALOG).reason).toBeNull();
  });
});

describe("MessageActions", () => {
  const base = {
    role: "assistant" as const,
    canCopy: true,
    onCopy: () => {},
    canRegenerate: true,
    regenerateLabel: "Regenerate" as const,
    onRegenerate: () => {},
    canEdit: false,
    onEdit: () => {},
    canContinue: false,
    onContinue: () => {},
    cutOff: false,
    copied: false,
  };

  it("Ask online is a cloud icon button that calls back", async () => {
    const onAskOnline = vi.fn();
    render(<MessageActions {...base} onAskOnline={onAskOnline} />);
    await userEvent.click(screen.getByRole("button", { name: "Ask online" }));
    expect(onAskOnline).toHaveBeenCalledTimes(1);
  });

  it("no Ask online when not given", () => {
    render(<MessageActions {...base} onAskOnline={null} />);
    expect(screen.queryByRole("button", { name: "Ask online" })).toBeNull();
  });

  it("More actions shows where and why instead of 'Answered by'", async () => {
    render(<MessageActions {...base} modelText="Local · Llama 3.2" routeText={routeText(LOCAL, CATALOG)} />);
    await userEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect((await screen.findByTestId("answer-model")).textContent).toBe("Answered on this computer · Llama 3.2");
    expect(screen.getByTestId("answer-route-reason").textContent).toBe("Auto starts on this computer.");
  });
});

describe("Auto in the picker", () => {
  it("is the first option, outside the sections, with a house", () => {
    render(<ModelChip models={CATALOG} value="auto" onChange={() => {}} error={null} onRetry={() => {}} />);
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options[0]).toBe("Auto");
    expect(options.filter((o) => o === "Auto")).toHaveLength(1);
    expect(screen.getAllByRole("group").map((g) => g.getAttribute("label"))).toEqual(["On this computer", "Online"]);
    expect(screen.getByText("Starts on this computer, goes online only when needed")).toBeTruthy();
  });

  it("a catalog with Auto and no usable model still links to Settings", () => {
    render(<ModelChip models={[AUTO, { ...LLAMA, enabled: false }]} value="auto" onChange={() => {}} error={null} onRetry={() => {}} />);
    expect(screen.getByRole("link", { name: /No model available/ })).toBeTruthy();
  });
});

describe("Settings row", () => {
  it("names Auto, never 'at home' or 'online'", () => {
    const shell = { online_ai_allowed: true } as MeShellState;
    expect(rowValueFor("models", { shell, models: { models: CATALOG, default_model_id: "auto" } })).toBe("Auto");
  });
});

describe("a home without a model on this computer (LUM-1224)", () => {
  const chip = (models: ModelDescriptor[]) =>
    render(<ModelChip autoOnlineOnly models={models} value="auto" onChange={() => {}} error={null} onRetry={() => {}} />);

  it("says what Auto does when it answers online", () => {
    chip([AUTO, CLAUDE]);
    expect(screen.getByText("Uses your online AI. Passages from your documents and your saved facts can go with a question; emails, photos and memories stay here.")).toBeTruthy();
  });

  it("keeps showing Auto when it is off, as a choice that can't be picked again", () => {
    chip([{ ...AUTO, enabled: false }, CLAUDE]);
    const auto = screen.getByRole("option", { name: "Auto" }) as HTMLOptionElement;
    expect(auto.selected).toBe(true);
    expect(auto.disabled).toBe(true);
    expect(screen.queryByText("Choose a model")).toBeNull();
  });

  it("has no house and promises nothing about this computer when Auto is off", () => {
    render(<ModelChip models={[{ ...AUTO, enabled: false }, CLAUDE]} value="auto" onChange={() => {}} error={null} onRetry={() => {}} />);
    expect(screen.queryByText(/Starts on this computer/)).toBeNull();
    expect(screen.getByText("Auto can't answer right now")).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Model" }).parentElement!.querySelector(".lucide-house")).toBeNull();
  });

  it("words the reason under an answer", () => {
    expect(routeText({ ...SENT, reasons: ["no_local_model"] }, CATALOG).reason).toBe("There is no model on this computer.");
  });
});
