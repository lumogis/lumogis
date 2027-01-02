// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The line under an answer whose deep research run is not finished (LUM-48).

import type { JSX } from "react";

import type { ApiClient } from "../../api/client";
import { stopResearch, type ActiveResearch } from "../../api/conversations";
import { RunLine } from "./RunLine";

function words({ step, done, total }: ActiveResearch): string {
  if (step === "waiting") return "Waiting for another research to finish…";
  if (step === "planning") return "Planning the research…";
  if (step === "searching") return "Searching the web…";
  if (step === "reading") return `Reading page ${Math.min(done + 1, total)} of ${total}`;
  return "Writing the report…";
}

export function ResearchLine({
  client,
  research,
  onStopped,
}: {
  client: ApiClient;
  research: ActiveResearch;
  onStopped: () => void;
}): JSX.Element {
  return (
    <RunLine
      testId="research-line"
      id={research.id}
      words={words(research)}
      failedWords="Couldn't stop the research. Try again."
      stop={() => stopResearch(client, research.id)}
      onStopped={onStopped}
    />
  );
}
