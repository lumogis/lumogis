// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import type { JSX } from "react";

import { Button } from "@/components/ui/button";

import { COPY } from "../copy";
import type { Progress } from "../run";
import { OfferList } from "./OfferList";
import { Notice, ViewTitle } from "./shared";

export function RunningView({ progress, onStop }: { progress: Progress | null; onStop: () => void }): JSX.Element {
  return (
    <div className="flex flex-col gap-3">
      <ViewTitle>{COPY.runningTitle}</ViewTitle>
      <Notice>
        {progress && progress.done < progress.total ? COPY.reading(progress.done + 1, progress.total) : COPY.starting}
      </Notice>
      {progress ? (
        <div
          role="progressbar"
          aria-label={COPY.runningTitle}
          aria-valuemin={0}
          aria-valuemax={progress.total}
          aria-valuenow={progress.done}
          className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
        >
          <div className="h-full bg-primary" style={{ width: `${(100 * progress.done) / progress.total}%` }} />
        </div>
      ) : null}
      <p className="m-0 text-sm text-muted-foreground">{COPY.takes}</p>
      <Button type="button" variant="outline" onClick={onStop}>
        {COPY.stop}
      </Button>
      {progress ? <OfferList offers={progress.offers} /> : null}
    </div>
  );
}
