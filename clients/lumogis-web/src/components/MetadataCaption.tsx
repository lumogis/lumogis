// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { Button } from "./Button";
import { useCopyToClipboard } from "../hooks/useCopyToClipboard";
import { middleEllipsis } from "../util/middleEllipsis";

export interface MetadataCaptionProps {
  value: string;
  label?: string;
  className?: string;
}

export function MetadataCaption({
  value,
  label = "Copy",
  className,
}: MetadataCaptionProps): JSX.Element {
  const { copied, copy } = useCopyToClipboard();

  return (
    <div className={["flex min-w-0 items-center gap-2 text-xs text-muted-foreground", className].filter(Boolean).join(" ")}>
      <code className="min-w-0 truncate font-mono" title={value}>
        {middleEllipsis(value)}
      </code>
      <Button
        type="button"
        variant="secondary"
        size="sm"
        data-testid="metadata-copy"
        className="h-auto shrink-0 px-1.5 py-0.5 text-xs pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px]"
        onClick={() => void copy(value)}
        aria-label={`${label}: ${value}`}
      >
        {copied ? "Copied" : label}
      </Button>
    </div>
  );
}
