// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the only way the app reaches PhoneQr, so the `qr` package stays out of the main
// chunk. The only error boundaries are the two app-level ones, so a chunk that fails to load
// (a stale chunk after an update, a captive portal, offline) must not throw: it renders a note.
// The fallbacks follow `showUrl`: an invite's token never gets a second text copy.

import { Suspense, lazy, type JSX } from "react";

import { INSTALL_COPY } from "../copy/install";
import type { PhoneQrProps } from "./PhoneQr";

function QrUnavailable({ url, showUrl = true }: PhoneQrProps): JSX.Element {
  return (
    <div className="flex flex-col items-start gap-2">
      <p role="note" className="m-0 text-sm">
        {INSTALL_COPY.qrUnavailable}
      </p>
      {showUrl ? <p className="m-0 text-sm break-all">{url}</p> : null}
    </div>
  );
}

const PhoneQr = lazy(() => import("./PhoneQr").catch(() => ({ default: QrUnavailable })));

export function LazyPhoneQr(props: PhoneQrProps): JSX.Element {
  const { url, showUrl = true } = props;
  return (
    <Suspense
      fallback={showUrl ? <p className="m-0 text-sm break-all">{url}</p> : <p className="m-0 text-sm">{INSTALL_COPY.qrLoading}</p>}
    >
      <PhoneQr {...props} />
    </Suspense>
  );
}
