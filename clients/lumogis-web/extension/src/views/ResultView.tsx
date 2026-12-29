// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import type { JSX } from "react";

import { Button } from "@/components/ui/button";

import { COPY, ENDINGS } from "../copy";
import type { RunResult } from "../run";
import { OfferList } from "./OfferList";
import { Notice, ViewTitle } from "./shared";

export function ResultView({ result, onNew }: { result: RunResult; onNew: () => void }): JSX.Element {
  const { ending, offers, leftOut } = result;
  const read = offers.length + leftOut.length > 0;
  return (
    <div className="flex flex-col gap-3">
      <ViewTitle>{COPY.resultTitle}</ViewTitle>
      <Notice alert={ending !== "done"}>{ENDINGS[ending]}</Notice>
      {read ? <h2 className="m-0 text-sm font-semibold">{offers.length ? COPY.fits(offers.length) : COPY.noneFit}</h2> : null}
      <OfferList offers={offers} />
      {leftOut.length ? (
        <details>
          <summary className="cursor-pointer text-sm font-medium">{COPY.leftOut(leftOut.length)}</summary>
          <OfferList offers={leftOut} />
        </details>
      ) : null}
      <Button type="button" onClick={onNew}>
        {COPY.newSearch}
      </Button>
    </div>
  );
}
