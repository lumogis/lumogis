// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the one place that knows the browser's install API. `beforeinstallprompt` fires
// once, early, before any component mounts, so `startInstallCapture()` (called from main.tsx)
// keeps the event for later. Chrome shows the prompt only from a user gesture and only once
// per event, so a prompt is dropped after it is used.
//
// When Chrome ships the `<install>` element or `navigator.install()` in stable, switch here;
// nothing outside this file changes.

interface BeforeInstallPromptEvent extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

export interface InstallSnapshot {
  canPrompt: boolean;
  installed: boolean;
  standalone: boolean;
}

let deferred: BeforeInstallPromptEvent | null = null;
let snapshot: InstallSnapshot = { canPrompt: false, installed: false, standalone: false };
let started = false;
const listeners = new Set<() => void>();

function update(next: Partial<InstallSnapshot>): void {
  const merged = { ...snapshot, ...next };
  if (
    merged.canPrompt === snapshot.canPrompt &&
    merged.installed === snapshot.installed &&
    merged.standalone === snapshot.standalone
  ) {
    return;
  }
  snapshot = merged;
  listeners.forEach((fn) => fn());
}

export function startInstallCapture(win: Window = window): void {
  if (started) return;
  started = true;
  if (typeof win.matchMedia === "function") {
    const mql = win.matchMedia("(display-mode: standalone)");
    update({ standalone: mql.matches });
    mql.addEventListener?.("change", (e: MediaQueryListEvent) => update({ standalone: e.matches }));
  }
  if ((win.navigator as Navigator & { standalone?: boolean }).standalone === true) {
    update({ standalone: true });
  }
  win.addEventListener("beforeinstallprompt", (e: Event) => {
    e.preventDefault();
    deferred = e as BeforeInstallPromptEvent;
    update({ canPrompt: true });
  });
  win.addEventListener("appinstalled", () => {
    deferred = null;
    update({ installed: true, canPrompt: false });
  });
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function getSnapshot(): InstallSnapshot {
  return snapshot;
}

/** Shows the browser's install prompt. Call from a click: browsers require a user gesture. */
export async function promptInstall(): Promise<"accepted" | "dismissed" | "unavailable"> {
  const event = deferred;
  if (!event) return "unavailable";
  // One prompt per event, whatever the answer.
  deferred = null;
  update({ canPrompt: false });
  try {
    await event.prompt();
    return (await event.userChoice).outcome;
  } catch {
    return "unavailable";
  }
}

export function __resetForTests(): void {
  deferred = null;
  snapshot = { canPrompt: false, installed: false, standalone: false };
  started = false;
  listeners.clear();
}
