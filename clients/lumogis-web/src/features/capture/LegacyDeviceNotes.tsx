// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Saved on this device before an update": rows with no owner (LUM-886). They are never uploaded
// by themselves; the member can sync one to their account or discard it. Moved from the old
// Outbox tab; the copy and the behaviour are unchanged.

import { useState } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { Button } from "../../components/ui/button";
import type { DescribedError } from "../../copy/errors";
import {
  claimLegacyOutboxItem,
  discardOutboxItem,
  outboxErrorToMessage,
  syncDeviceNotes,
  type DeviceNote,
} from "../../pwa/captureOutbox";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { linkHost } from "./noteLinks";

/** Short, recognisable label for a legacy (ownerless) row: title, text start, URL host, else "Voice clip". */
function legacyPreview(row: DeviceNote): string {
  if (row.fields.title) return row.fields.title.slice(0, 40);
  if (row.fields.text) return row.fields.text.slice(0, 40);
  if (row.fields.url) return linkHost(row.fields.url);
  return "Voice clip";
}

export function LegacyDeviceNotes({
  rows,
  ownerId,
  onChanged,
}: {
  rows: DeviceNote[];
  ownerId: string;
  onChanged: () => void;
}): JSX.Element | null {
  const { client } = useAuth();
  const online = useOnlineStatus();
  const { confirm, dialog } = useConfirm();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<DescribedError | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  if (rows.length === 0) return dialog;

  const fail = (message: string): void => setError({ message, details: null, code: null, status: null });

  const claim = async (localId: string): Promise<void> => {
    setError(null);
    setInfo(null);
    if (!online) {
      fail("Connect to Lumogis, then sync this capture to your account.");
      return;
    }
    setBusy(true);
    try {
      if (!(await claimLegacyOutboxItem(localId, ownerId))) {
        fail("That capture is no longer available to claim.");
      } else {
        const r = await syncDeviceNotes(client, ownerId, { onlyIds: [localId] });
        if (r.stopped) setInfo("Sync stopped because you signed out.");
        else if (r.failed > 0) fail("Sync failed.");
        else setInfo("Synced to your account.");
      }
      onChanged();
    } catch (e) {
      fail(outboxErrorToMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const discard = async (localId: string): Promise<void> => {
    const ok = await confirm({
      title: "Discard this note?",
      description: "It is removed from this device and can't be brought back.",
      confirmLabel: "Discard",
    });
    if (!ok) return;
    setBusy(true);
    try {
      await discardOutboxItem(localId, ownerId);
      onChanged();
    } catch (e) {
      fail(outboxErrorToMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div data-testid="capture-outbox-legacy-panel" className="mb-4">
      <PageSection
        title="Saved on this device before an update"
        description="These were saved before Lumogis recorded who saved them, so anyone who signs in on this device can see them. Sync one to your account only if it is yours."
      >
        <ul data-testid="capture-outbox-legacy-list" className="m-0 flex list-none flex-col p-0">
          {rows.map((row) => (
            <li
              key={row.local_capture_id}
              className="flex flex-wrap items-center justify-between gap-2 border-b py-2 last:border-b-0"
            >
              <span className="min-w-0 truncate text-sm">{legacyPreview(row)}</span>
              <span className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={busy || !online}
                  onClick={() => void claim(row.local_capture_id)}
                >
                  Sync to my account
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  onClick={() => void discard(row.local_capture_id)}
                >
                  Discard
                </Button>
              </span>
            </li>
          ))}
        </ul>
        <ErrorAlert error={error} className="mt-2" />
        {info ? <p className="mt-2 text-sm text-muted-foreground">{info}</p> : null}
      </PageSection>
      {dialog}
    </div>
  );
}
