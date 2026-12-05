// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { Fragment, type JSX } from "react";

import type { Rich } from "../copy/install";

/** A plain string, or segments where `{ b }` is bold. Text nodes only: never HTML. */
export function RichText({ text }: { text: Rich }): JSX.Element {
  if (typeof text === "string") return <>{text}</>;
  return (
    <>
      {text.map((seg, i) =>
        typeof seg === "string" ? <Fragment key={i}>{seg}</Fragment> : <strong key={i}>{seg.b}</strong>,
      )}
    </>
  );
}
