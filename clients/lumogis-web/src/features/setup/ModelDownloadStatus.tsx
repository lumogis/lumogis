// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the start-up AI model download, in three places: a card on the setup page, a
// banner in the shell, and one line (tour Done step, empty chat). All three read one query,
// so there is one request per interval per tab. Words come from copy/modelDownload.ts.

import type { JSX } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { docUrl } from "../../copy/docLinks";
import {
  describeModelDownload,
  type ModelDownloadVariant,
  type ModelDownloadView,
} from "../../copy/modelDownload";
import type { ModelDownload } from "../../api/setup";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { useModelDownload } from "./useModelDownload";

const WHAT_TO_CHECK_URL = docUrl("docs/guides/troubleshooting.md", "the-first-download-seems-stuck");

export interface ModelDownloadStatusProps {
  variant: ModelDownloadVariant;
  /** The Done step announces "Chat is ready." once the download is done. */
  announceReady?: boolean;
  /** Tests (and callers that already hold the block) can pass it instead of polling. */
  models?: ModelDownload | null;
}

function Body({ view, variant }: { view: ModelDownloadView; variant: ModelDownloadVariant }): JSX.Element {
  return (
    <>
      {/* The bar is outside the live region: a bar that moves every 2 s must not be read out. */}
      {view.showBar && (
        <progress
          {...(view.percent !== null ? { value: view.percent, max: 100 } : {})}
          aria-label="Model download"
          className="mt-2 h-2 w-full overflow-hidden rounded-full bg-muted [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary [&::-webkit-progress-value]:transition-all"
          data-testid={`model-download-bar-${variant}`}
        />
      )}
      {view.showHelpLink && (
        <a
          href={WHAT_TO_CHECK_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="mt-1 inline-block text-sm underline"
        >
          What to check<span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
    </>
  );
}

export function ModelDownloadStatus({
  variant,
  announceReady = false,
  models,
}: ModelDownloadStatusProps): JSX.Element | null {
  const polled = useModelDownload();
  const { user } = useAuth();
  const m = models === undefined ? polled : models;
  const view = describeModelDownload(m, {
    variant,
    isAdmin: user?.role === "admin",
    announceReady,
  });
  if (!view.visible) return null;

  if (variant === "line") {
    return (
      <p
        role="status"
        aria-live="polite"
        className="m-0 text-sm text-muted-foreground"
        data-testid="model-download-line"
      >
        {view.title}
      </p>
    );
  }

  return (
    <Alert
      variant={view.tone === "warning" ? "destructive" : "default"}
      role="group"
      data-testid={`model-download-${variant}`}
      className={variant === "card" ? "text-left" : undefined}
    >
      <AlertTitle>
        <span role="status" aria-live="polite">
          {view.title}
        </span>
      </AlertTitle>
      {view.lines.length > 0 && (
        <AlertDescription>
          <div role="status" aria-live="polite" className="flex flex-col gap-0.5">
            {view.lines.map((l) => (
              <span key={l}>{l}</span>
            ))}
          </div>
        </AlertDescription>
      )}
      <Body view={view} variant={variant} />
    </Alert>
  );
}
