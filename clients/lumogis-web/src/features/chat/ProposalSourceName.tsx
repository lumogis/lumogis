// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The name of what a prepared card was read from (LUM-1212), linked when there is a page.

import { Link } from "react-router-dom";

import type { ProposalSource } from "../../api/chat";
import * as copy from "../../copy/proposals";

export function SourceName({ source }: { source: ProposalSource }): JSX.Element {
  const href =
    source.kind === "document" && source.document_id != null
      ? `/documents/${source.document_id}`
      : source.kind === "note" && source.capture_id
        ? `/capture/${encodeURIComponent(source.capture_id)}`
        : null;
  if (source.kind === "chat") return <>{copy.EARLIER_ANSWER}</>;
  if (source.kind === "message") return <>{copy.YOUR_MESSAGE}</>;
  return href ? (
    <Link to={href}>
      <em>{source.title}</em>
    </Link>
  ) : (
    <em>{source.title}</em>
  );
}
