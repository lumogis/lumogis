// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Download ZIP" of the signed-in member's own data: Settings → Download my data, and the step
// offered before an account is deleted (LUM-188).
import { useState } from "react";

import { apiErrorFrom } from "../../api/client";
import { useAuth } from "../../auth/AuthProvider";
import { describeError, type DescribedError } from "../../copy/errors";
import { downloadBlob } from "../../lib/downloadBlob";
import { parseFilenameFromContentDisposition } from "../../util/contentDisposition";

export interface ExportDownload {
  /** The ZIP arrived and was handed to the browser. */
  started: boolean;
  pending: boolean;
  error: DescribedError | null;
  download: () => Promise<void>;
}

export function useExportDownload(): ExportDownload {
  const { client } = useAuth();
  const [started, setStarted] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<DescribedError | null>(null);

  async function download(): Promise<void> {
    setStarted(false);
    setError(null);
    setPending(true);
    const fail = (e: unknown): void =>
      setError(
        describeError(e, {
          action: "prepare your download",
          statuses: { 413: "Archive too large; contact your admin." },
        }),
      );
    try {
      const res = await client.fetchOnce("/api/v1/me/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        fail(await apiErrorFrom(res));
        return;
      }
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition");
      downloadBlob(blob, parseFilenameFromContentDisposition(cd) ?? "export.zip");
      setStarted(true);
    } catch (e) {
      fail(e);
    } finally {
      setPending(false);
    }
  }

  return { started, pending, error, download };
}
