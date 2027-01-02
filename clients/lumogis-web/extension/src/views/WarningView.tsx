// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import type { JSX } from "react";

import { Button } from "@/components/ui/button";

import { COPY } from "../copy";
import { recipeFor } from "../sites";
import { ViewTitle } from "./shared";

export function WarningView({ host, onGo, onNot }: { host: string; onGo: () => void; onNot: () => void }): JSX.Element {
  const recipe = recipeFor(host);
  return (
    <div className="flex flex-col gap-3">
      <ViewTitle>{COPY.warnTitle}</ViewTitle>
      <div role="note" className="rounded-lg border-2 border-warning p-3 text-sm">
        {recipe ? (
          <>
            <p className="m-0 mb-2 font-semibold">{COPY.warnKnown(recipe.name)}</p>
            <p className="m-0">{COPY.warnKnownRest}</p>
          </>
        ) : (
          <p className="m-0">{COPY.warnOther(host)}</p>
        )}
      </div>
      <Button type="button" onClick={onGo}>
        {COPY.warnGo}
      </Button>
      <Button type="button" variant="outline" onClick={onNot}>
        {COPY.warnNot}
      </Button>
    </div>
  );
}
