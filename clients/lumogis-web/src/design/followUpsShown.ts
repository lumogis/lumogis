// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Suggest follow-up questions" (LUM-1041): a per-browser display choice, on by
// default. Same pattern as `thinkingShown.ts`: the key holds "1" when it is OFF, so
// a missing key or blocked storage (private mode) means on. Off means Lumogis Web
// makes no follow-up request at all, on this device only.

import { useCallback, useEffect, useState } from "react";

const STORAGE_KEY = "lumogis-followups-hidden";
const CHANGE_EVENT = "lumogis:followups-shown";

export function getFollowUpsShown(): boolean {
  try {
    if (typeof localStorage === "undefined") return true;
    return localStorage.getItem(STORAGE_KEY) !== "1";
  } catch {
    return true;
  }
}

export function setFollowUpsShown(on: boolean): void {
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
export function useFollowUpsShown(): [boolean, (on: boolean) => void] {
  const [shown, setShown] = useState(getFollowUpsShown);
  useEffect(() => {
    const onChange = (e: Event) => setShown(Boolean((e as CustomEvent<boolean>).detail));
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY || e.key === null) setShown(getFollowUpsShown());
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
    setFollowUpsShown(on);
  }, []);
  return [shown, set];
}
