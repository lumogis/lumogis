// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the install store and the detected platform as one hook.

import { useMemo, useSyncExternalStore } from "react";

import { detectPlatform, type Platform } from "./platform";
import { getSnapshot, promptInstall, subscribe } from "./installStore";

export interface InstallState {
  platform: Platform;
  canPrompt: boolean;
  installed: boolean;
  promptInstall: typeof promptInstall;
}

export function useInstallState(): InstallState {
  const snap = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const detected = useMemo(() => detectPlatform(), []);
  const standalone = detected.standalone || snap.standalone || snap.installed;
  // Memoised on its three fields: the tour memoises its step list on this object.
  const platform = useMemo<Platform>(
    () => ({ os: detected.os, browser: detected.browser, standalone }),
    [detected.os, detected.browser, standalone],
  );
  return { platform, canPrompt: snap.canPrompt, installed: snap.installed, promptInstall };
}
