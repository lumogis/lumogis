// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { notifyError } from "../../src/copy/feedback";
import { COPY_FAILED_COPY, useCopyToClipboard } from "../../src/hooks/useCopyToClipboard";

vi.mock("../../src/copy/feedback", () => ({ notifyError: vi.fn() }));

describe("useCopyToClipboard", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.mocked(notifyError).mockClear();
    Reflect.deleteProperty(globalThis, "ClipboardItem");
  });

  it("reports copied for two seconds", async () => {
    vi.useFakeTimers();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const { result } = renderHook(() => useCopyToClipboard());
    await act(async () => {
      await result.current.copy("hi");
    });
    expect(writeText).toHaveBeenCalledWith("hi");
    expect(result.current.copied).toBe(true);
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(result.current.copied).toBe(false);
  });

  it("copyRich sets copied", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const { result } = renderHook(() => useCopyToClipboard());
    await act(async () => {
      await result.current.copyRich("<b>hi</b>", "hi");
    });
    expect(writeText).toHaveBeenCalledWith("hi"); // jsdom has no ClipboardItem: the plain fallback
    expect(result.current.copied).toBe(true);
    expect(result.current.failed).toBe(false);
  });

  it("a refused clipboard sets failed and toasts once", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("no")), write: vi.fn().mockRejectedValue(new Error("no")) },
      configurable: true,
    });
    const { result } = renderHook(() => useCopyToClipboard());
    await act(async () => {
      await result.current.copyRich("<b>hi</b>", "hi");
    });
    expect(result.current.failed).toBe(true);
    expect(result.current.copied).toBe(false);
    expect(notifyError).toHaveBeenCalledTimes(1);
    expect(notifyError).toHaveBeenCalledWith(expect.objectContaining({ message: COPY_FAILED_COPY }));
  });

  it("plain copy refused is visible too", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("no")) },
      configurable: true,
    });
    const { result } = renderHook(() => useCopyToClipboard());
    await act(async () => {
      await result.current.copy("hi");
    });
    expect(result.current.copied).toBe(false);
    expect(result.current.failed).toBe(true);
  });

  it("failed clears after two seconds", async () => {
    vi.useFakeTimers();
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("no")) },
      configurable: true,
    });
    const { result } = renderHook(() => useCopyToClipboard());
    await act(async () => {
      await result.current.copy("hi");
    });
    expect(result.current.failed).toBe(true);
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(result.current.failed).toBe(false);
  });

  it("writes before its first await (Safari needs the user gesture)", () => {
    const calls: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn(() => (calls.push("write"), Promise.resolve())) },
      configurable: true,
    });
    const { result } = renderHook(() => useCopyToClipboard());
    void result.current.copy("hi");
    calls.push("after-call");
    expect(calls).toEqual(["write", "after-call"]);
  });
});
