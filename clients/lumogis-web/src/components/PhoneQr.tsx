// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — a QR code drawn in the browser: the `qr` package's raw matrix as ONE svg <path>.
// No network, no innerHTML, no canvas. Colours are literal: a dark theme must not draw light
// modules on the white quiet zone, or the code would not scan. Reach it through PhoneQrLazy.

import { encodeQR } from "qr";
import { useMemo, type JSX, type ReactNode } from "react";

import { INSTALL_COPY } from "../copy/install";
import { qrPath, qrPixelSize } from "./qrPath";

export interface PhoneQrProps {
  url: string;
  /** px; the Phone page and the tour use the default, the invite dialog passes 256. */
  minSize?: number;
  /** aria-label; default "QR code for {url}". */
  label?: string;
  /** Visible URL text under the code (default true; the invite dialog turns it off). */
  showUrl?: boolean;
  caption?: ReactNode;
}

export default function PhoneQr({ url, minSize = 192, label, showUrl = true, caption }: PhoneQrProps): JSX.Element {
  const drawn = useMemo(() => {
    try {
      // `border: 4` is the quiet zone the spec asks for; qrPath adds none.
      return qrPath(encodeQR(url, "raw", { ecc: "medium", border: 4 }));
    } catch {
      return null;
    }
  }, [url]);

  if (!drawn) {
    return (
      <div className="flex flex-col items-start gap-2">
        <p role="note" className="m-0 text-sm">
          {INSTALL_COPY.qrTooLong}
        </p>
        {showUrl ? <p className="m-0 text-sm break-all">{url}</p> : null}
      </div>
    );
  }

  const size = qrPixelSize(drawn.dimension, minSize);
  return (
    <figure className="m-0 flex flex-col items-start gap-2">
      <svg
        role="img"
        aria-label={label ?? INSTALL_COPY.qrLabel(url)}
        width={size}
        height={size}
        viewBox={`0 0 ${drawn.dimension} ${drawn.dimension}`}
        shapeRendering="crispEdges"
        className="max-w-full"
      >
        <rect width={drawn.dimension} height={drawn.dimension} fill="#fff" />
        <path d={drawn.d} fill="#000" />
      </svg>
      {showUrl ? <p className="m-0 text-sm break-all select-text">{url}</p> : null}
      {caption ? <figcaption className="text-sm text-muted-foreground">{caption}</figcaption> : null}
    </figure>
  );
}
