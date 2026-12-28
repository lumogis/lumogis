// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The progress of a model download (LUM-1061), shared with the standard model block (LUM-1085).

import type { OllamaPullJob } from "../../api/adminOllama";

export function PullProgress({ job }: { job: OllamaPullJob }): JSX.Element {
  return (
    <div className="mb-3 max-w-sm" aria-busy="true">
      <p role="status" className="mt-0 mb-1 text-sm">
        Downloading {job.model_name}
        {job.status_message ? ` — ${job.status_message}` : ""}
      </p>
      {job.progress_pct != null ? (
        <progress
          value={job.progress_pct}
          max={100}
          aria-label="Local AI download progress"
          className="h-2 w-full"
        />
      ) : (
        <p className="m-0 text-sm text-muted-foreground">Preparing download…</p>
      )}
    </div>
  );
}
