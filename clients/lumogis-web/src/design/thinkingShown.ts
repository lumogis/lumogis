// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Show the model's thinking" (LUM-1013): a per-browser display choice, on by
// default, that shows or hides the folded thinking block above an answer. Same
// pattern as `devTools.ts`, stored the other way round: the key holds "1" when
// the thinking is HIDDEN, so a missing key or blocked storage (private mode)
// means shown. Turning it off only hides it on this device.

import { useCallback, useEffect, useState } from "react";

const STORAGE_KEY = "lumogis-thinking-hidden";
const CHANGE_EVENT = "lumogis:thinking-shown";

export function getThinkingShown(): boolean {
  try {
    if (typeof localStorage === "undefined") return true;
    return localStorage.getItem(STORAGE_KEY) !== "1";
  } catch {
    return true;
  }
}

export function setThinkingShown(on: boolean): void {
  try {
    if (typeof localStorage !== "undefined") {
      if (on) localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, "1");
    }
  } catch {
    /* storage blocked: the choice lasts for this page only */
  }
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent(CHANGE_EVENT, { detail: on }));
}

/** The current choice, kept in step across components and other tabs. */
export function useThinkingShown(): [boolean, (on: boolean) => void] {
  const [shown, setShown] = useState(getThinkingShown);
  useEffect(() => {
    const onChange = (e: Event) => setShown(Boolean((e as CustomEvent<boolean>).detail));
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY || e.key === null) setShown(getThinkingShown());
    };
    window.addEventListener(CHANGE_EVENT, onChange);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CHANGE_EVENT, onChange);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  const set = useCallback((on: boolean) => {
    setShown(on);
    setThinkingShown(on);
  }, []);
  return [shown, set];
}
