// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The line under an answer that is still being worked on (a marketplace search, LUM-1211, or a
// research run, LUM-48): what it is doing, with Stop. The chat is read every 5 seconds while it
// shows; once Core has written the result into the answer, the line is gone.

import { useState, type JSX } from "react";

import { Button } from "@/components/ui/button";

export function RunLine({
  testId,
  id,
  words,
  failedWords,
  stop,
  onStopped,
}: {
  testId: string;
  /** The run Stop belongs to. */
  id: string;
  words: string;
  failedWords: string;
  stop: () => Promise<void>;
  onStopped: () => void;
}): JSX.Element {
  /** The id Stop was pressed for: a browser hears of it only with its next sign of life. */
  const [stopping, setStopping] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  const press = async (): Promise<void> => {
    setStopping(id);
    setFailed(false);
    try {
      await stop();
      onStopped();
    } catch {
      setStopping(null);
      setFailed(true);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" data-testid={testId}>
      <span role="status">{words}</span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="pointer-coarse:h-[44px]"
        disabled={stopping === id}
        onClick={() => void press()}
      >
        {stopping === id ? "Stopping…" : "Stop"}
      </Button>
      {failed ? (
        <span role="alert" className="text-destructive">
          {failedWords}
        </span>
      ) : null}
    </div>
  );
}
