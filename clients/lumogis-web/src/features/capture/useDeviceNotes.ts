// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The notes this member has kept on this device (LUM-977 step 2b): every row with unsent content,
// new or an edit of a server note, plus the ownerless rows saved before LUM-886. Refreshed on the
// store's change event (this tab and other tabs).

import { useCallback, useEffect, useRef, useState } from "react";

import {
  listDeviceNotes,
  listLegacyOutboxItems,
  onDeviceNotesChanged,
  type DeviceNote,
} from "../../pwa/captureOutbox";

export interface DeviceNotesState {
  /** Rows with unsent content (new or edit, with or without a server id). */
  pending: DeviceNote[];
  /** Rows with no owner: shown in "Saved on this device before an update". */
  legacy: DeviceNote[];
  /** False until the first listing has come back. */
  loaded: boolean;
  refresh: () => Promise<void>;
}

export function useDeviceNotes(ownerId: string): DeviceNotesState {
  const [pending, setPending] = useState<DeviceNote[]>([]);
  const [legacy, setLegacy] = useState<DeviceNote[]>([]);
  const [loaded, setLoaded] = useState(false);
  // Only the latest listing may land: an older one can finish later, and one started for the
  // previous member must never show after a member change (the hook is not remounted then).
  const latest = useRef(0);

  const refresh = useCallback(async () => {
    if (!ownerId) return;
    const ticket = ++latest.current;
    try {
      const rows = await listDeviceNotes(ownerId);
      const old = await listLegacyOutboxItems();
      if (ticket !== latest.current) return;
      setPending(rows);
      setLegacy(old);
      setLoaded(true);
    } catch {
      if (ticket === latest.current) setLoaded(true);
    }
  }, [ownerId]);

  useEffect(() => {
    void refresh();
    const off = onDeviceNotesChanged(() => void refresh());
    return () => {
      latest.current += 1;
      off();
    };
  }, [refresh]);

  return { pending, legacy, loaded, refresh };
}
