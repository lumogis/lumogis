// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// W10: the open-at-message logic on its own (LUM-1049), without the page around it.

import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ConversationDetail } from "../../../src/api/conversations";
import { useOpenAtMessage, type OpenAtMessageArgs } from "../../../src/features/chat/useOpenAtMessage";

const CHAT = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";

function detailOf(ids: string[], conversationId = CHAT): ConversationDetail {
  return { conversation_id: conversationId, messages: ids.map((id) => ({ message_id: id })) } as unknown as ConversationDetail;
}

function loc(search: string, key = "k1") {
  return { key, pathname: `/chat/${CHAT}`, search, state: null };
}

let scrolled: string[];
beforeEach(async () => {
  // Let the previous test's second-frame scroll fire before this one starts counting.
  await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
  scrolled = [];
  document.body.innerHTML = '<div data-message-id="m2"></div><div data-message-id="m9"></div>';
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push(this.getAttribute("data-message-id") ?? "");
  };
});
afterEach(() => {
  // @ts-expect-error the stub is removed again
  delete Element.prototype.scrollIntoView;
  document.body.innerHTML = "";
});

function setup(over: Partial<OpenAtMessageArgs> = {}) {
  const args: OpenAtMessageArgs = {
    conversationId: CHAT,
    readOnly: false,
    detail: detailOf(["m1", "m2"]),
    refetchDetail: vi.fn(async () => undefined),
    renderedMessageIds: new Set(["m1", "m2"]),
    stick: { attach: vi.fn(), detach: vi.fn() },
    goToVersion: vi.fn(async () => undefined),
    location: loc("?m=m2"),
    navigate: vi.fn() as unknown as OpenAtMessageArgs["navigate"],
    ...over,
  };
  const hook = renderHook((p: OpenAtMessageArgs) => useOpenAtMessage(p), { initialProps: args });
  return { args, hook };
}

describe("useOpenAtMessage (LUM-1049, W10)", () => {
  it("scrolls to the anchor, detaches the stick, marks it and drops m from the URL", () => {
    const { args, hook } = setup();
    expect(args.stick.detach).toHaveBeenCalledTimes(1);
    expect(scrolled[0]).toBe("m2");
    expect(hook.result.current.foundId).toBe("m2");
    expect(args.navigate).toHaveBeenCalledWith({ pathname: `/chat/${CHAT}`, search: "" }, { replace: true, state: null });
  });

  it("scrolls again after two animation frames", async () => {
    setup();
    await waitFor(() => expect(scrolled.length).toBeGreaterThanOrEqual(2));
  });

  it("waits for the row to be rendered, not only the cached detail", () => {
    const { args, hook } = setup({ renderedMessageIds: new Set(["m1"]) });
    expect(scrolled).toHaveLength(0);
    hook.rerender({ ...args, renderedMessageIds: new Set(["m1", "m2"]) });
    expect(scrolled[0]).toBe("m2");
  });

  it("a second click on the same result (a new location key) scrolls again", () => {
    const { args, hook } = setup();
    expect(scrolled.filter((s) => s === "m2")).toHaveLength(1);
    hook.rerender({ ...args, location: loc("", "k1b") }); // m dropped
    hook.rerender({ ...args, location: loc("?m=m2", "k2") });
    expect(scrolled.filter((s) => s === "m2").length).toBeGreaterThanOrEqual(2);
    expect(args.stick.detach).toHaveBeenCalledTimes(2);
  });

  it("a message newer than the cache: refetches once, then scrolls, with no other-version line", async () => {
    const refetchDetail = vi.fn(async () => undefined);
    const { args, hook } = setup({ detail: detailOf(["m1"]), refetchDetail, renderedMessageIds: new Set(["m1"]), location: loc("?m=m9") });
    expect(refetchDetail).toHaveBeenCalledTimes(1);
    expect(hook.result.current.otherVersionId).toBeNull();
    hook.rerender({ ...args, detail: detailOf(["m1", "m9"]), refetchDetail, renderedMessageIds: new Set(["m1", "m9"]), location: loc("?m=m9") });
    expect(scrolled[0]).toBe("m9");
    expect(hook.result.current.otherVersionId).toBeNull();
    expect(refetchDetail).toHaveBeenCalledTimes(1);
  });

  it("another version: after the one refetch the line is offered; Show that version, then the scroll still happens", async () => {
    const goToVersion = vi.fn(async () => undefined);
    const refetchDetail = vi.fn(async () => undefined);
    const { args, hook } = setup({ detail: detailOf(["m1"]), refetchDetail, goToVersion, renderedMessageIds: new Set(["m1"]), location: loc("?m=m9") });
    await waitFor(() => expect(hook.result.current.otherVersionId).toBe("m9"));
    expect(scrolled).toHaveLength(0);
    expect(refetchDetail).toHaveBeenCalledTimes(1);
    act(() => hook.result.current.showThatVersion());
    expect(goToVersion).toHaveBeenCalledWith("m9");
    // the switch landed: the id is on the path now, same location key
    hook.rerender({ ...args, detail: detailOf(["m1", "m9"]), refetchDetail, goToVersion, renderedMessageIds: new Set(["m1", "m9"]), location: loc("?m=m9") });
    expect(scrolled[0]).toBe("m9");
    expect(hook.result.current.otherVersionId).toBeNull();
  });

  it("a read-only chat ignores m: no refetch, no line, no scroll", () => {
    const refetchDetail = vi.fn(async () => undefined);
    const { hook } = setup({ readOnly: true, detail: detailOf(["m1"]), refetchDetail, location: loc("?m=m9") });
    expect(refetchDetail).not.toHaveBeenCalled();
    expect(hook.result.current.otherVersionId).toBeNull();
    expect(scrolled).toHaveLength(0);
  });

  it("a detail of another chat is not used", () => {
    setup({ detail: detailOf(["m2"], OTHER) });
    expect(scrolled).toHaveLength(0);
  });

  it("re-attaches on every chat change, with an anchor too (the scroll detaches again)", () => {
    const { args, hook } = setup({ location: loc("", "k0") });
    expect(args.stick.attach).not.toHaveBeenCalled();
    hook.rerender({ ...args, conversationId: OTHER, location: loc("", "k3") });
    expect(args.stick.attach).toHaveBeenCalledTimes(1);
    hook.rerender({ ...args, conversationId: CHAT, detail: detailOf(["m1"]), location: loc("?m=m9", "k4") });
    expect(args.stick.attach).toHaveBeenCalledTimes(2);
  });
});
