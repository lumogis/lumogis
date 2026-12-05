// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — "Add to Home Screen" on an iPhone or iPad, per browser. No promise of an exact
// share-sheet layout (iOS 26 reports vary). Shared by the Phone page and the iPhone sheet.

import { Share } from "lucide-react";
import type { JSX } from "react";

import { RichText } from "../../components/RichText";
import { INSTALL_COPY, type Steps } from "../../copy/install";
import type { InstallBrowser } from "../../pwa/install/platform";

function Ordered({ steps, shareIcon }: { steps: Steps; shareIcon?: boolean }): JSX.Element {
  return (
    <ol className="m-0 flex list-decimal flex-col gap-1 pl-5 text-sm">
      {steps.map((step, i) => (
        <li key={i}>
          {shareIcon && i === 0 ? <Share aria-hidden="true" className="mr-1 inline size-4 align-text-bottom" /> : null}
          <RichText text={step} />
        </li>
      ))}
    </ol>
  );
}

export function IosSteps({ browser }: { browser: InstallBrowser }): JSX.Element {
  return (
    <div className="flex flex-col gap-2">
      {browser === "safari" ? (
        <Ordered steps={INSTALL_COPY.ios.safari} shareIcon />
      ) : browser === "chrome" || browser === "edge" ? (
        <Ordered steps={INSTALL_COPY.ios.chromeEdge} />
      ) : (
        <p className="m-0 text-sm">
          <RichText text={INSTALL_COPY.ios.other} />
        </p>
      )}
      {/* A Home Screen web app keeps its own sign-in, separate from Safari's. */}
      <p className="m-0 text-sm text-muted-foreground">{INSTALL_COPY.appSignIn}</p>
    </div>
  );
}
