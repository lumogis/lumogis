// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — the early capture of beforeinstallprompt / appinstalled.

import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  __resetForTests,
  getSnapshot,
  promptInstall,
  startInstallCapture,
  subscribe,
} from "../../../src/pwa/install/installStore";

class FakeWindow extends EventTarget {
  navigator = { standalone: false };
  matchMedia = undefined as unknown;
}

function promptEvent(outcome: "accepted" | "dismissed" = "accepted", reject = false) {
  const e = new Event("beforeinstallprompt", { cancelable: true }) as Event & {
    prompt: ReturnType<typeof vi.fn>;
    userChoice: Promise<{ outcome: string }>;
  };
  e.prompt = vi.fn(async () => {
    if (reject) throw new Error("not allowed");
  });
  e.userChoice = Promise.resolve({ outcome });
  return e;
}

describe("installStore", () => {
  let win: FakeWindow;
  beforeEach(() => {
    __resetForTests();
    win = new FakeWindow();
    startInstallCapture(win as unknown as Window);
  });

  it("keeps the event, prevents the default mini-bar and tells subscribers once", () => {
    const fn = vi.fn();
    subscribe(fn);
    const e = promptEvent();
    win.dispatchEvent(e);
    expect(e.defaultPrevented).toBe(true);
    expect(getSnapshot().canPrompt).toBe(true);
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("promptInstall shows the prompt once, returns the answer, then there is nothing left to prompt", async () => {
    const e = promptEvent("accepted");
    win.dispatchEvent(e);
    expect(await promptInstall()).toBe("accepted");
    expect(e.prompt).toHaveBeenCalledTimes(1);
    expect(getSnapshot().canPrompt).toBe(false);
    expect(await promptInstall()).toBe("unavailable");
    expect(e.prompt).toHaveBeenCalledTimes(1);
  });

  it("a prompt() that rejects is 'unavailable' and clears canPrompt", async () => {
    win.dispatchEvent(promptEvent("accepted", true));
    expect(await promptInstall()).toBe("unavailable");
    expect(getSnapshot().canPrompt).toBe(false);
  });

  it("with no captured event it is 'unavailable'", async () => {
    expect(await promptInstall()).toBe("unavailable");
  });

  it("appinstalled marks it installed and drops the prompt", () => {
    win.dispatchEvent(promptEvent());
    win.dispatchEvent(new Event("appinstalled"));
    expect(getSnapshot()).toMatchObject({ installed: true, canPrompt: false });
  });

  it("starting twice attaches the listeners once", () => {
    startInstallCapture(win as unknown as Window);
    const fn = vi.fn();
    subscribe(fn);
    win.dispatchEvent(promptEvent());
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("getSnapshot keeps its identity between changes", () => {
    const a = getSnapshot();
    expect(getSnapshot()).toBe(a);
    win.dispatchEvent(promptEvent());
    expect(getSnapshot()).not.toBe(a);
  });

  it("follows a display-mode change", () => {
    __resetForTests();
    let onChange: ((e: { matches: boolean }) => void) | undefined;
    const w = new FakeWindow();
    w.matchMedia = () => ({
      matches: false,
      addEventListener: (_: string, fn: (e: { matches: boolean }) => void) => {
        onChange = fn;
      },
    });
    startInstallCapture(w as unknown as Window);
    expect(getSnapshot().standalone).toBe(false);
    onChange?.({ matches: true });
    expect(getSnapshot().standalone).toBe(true);
  });
});
