// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1210 — Settings → Lumogis in your browser: the extension to download, how to load it, the
// connection code, and the browsers that hold one.

import { useMemo, type JSX } from "react";

import { PageSection } from "@/components/page/PageSection";
import { buttonVariants } from "@/components/ui/button";
import { BROWSER_SEARCH_COPY as COPY } from "../../copy/browserSearch";
import { BROWSER_SEARCH_DOC_URL } from "../../copy/docLinks";
import { detectPlatform } from "../../pwa/install/platform";
import { DeviceKeys } from "../install/DeviceKeys";
import { connectionCode } from "./connectionCode";
import { isBrowserKey } from "./mcpTokenDisplay";

export const EXTENSION_ZIP = "/lumogis-browser-extension.zip";
const LINK = "text-accent-text underline underline-offset-2";

export function BrowserSearchView(): JSX.Element {
  const { os, browser } = useMemo(() => detectPlatform(), []);
  const supported = os === "desktop" && (browser === "chrome" || browser === "edge");
  const [name, address] = browser === "edge" ? (["Edge", "edge://extensions"] as const) : (["Chrome", "chrome://extensions"] as const);
  const guide = (
    <p className="m-0 text-sm">
      <a href={BROWSER_SEARCH_DOC_URL} target="_blank" rel="noopener noreferrer" className={LINK}>
        {COPY.setUp.guide}
      </a>
    </p>
  );
  return (
    <>
      <PageSection title={COPY.what.title}>
        <ul className="m-0 flex list-disc flex-col gap-1 pl-5 text-sm">
          {COPY.what.lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </PageSection>
      <PageSection title={COPY.sites.title}>
        <p className="m-0 text-sm">{COPY.sites.line}</p>
      </PageSection>
      {supported ? (
        <PageSection title={COPY.setUp.title}>
          <div className="flex flex-col items-start gap-3">
            <ol className="m-0 flex list-decimal flex-col gap-2 pl-5 text-sm">
              <li>
                <p className="m-0 mb-2">{COPY.setUp.downloadStep}</p>
                <a href={EXTENSION_ZIP} download className={buttonVariants()}>
                  {COPY.setUp.download}
                </a>
              </li>
              <li>{COPY.setUp.loadStep(name, address)}</li>
              <li>{COPY.setUp.codeStep}</li>
              <li>{COPY.setUp.chatStep}</li>
            </ol>
            {guide}
          </div>
        </PageSection>
      ) : (
        <PageSection title={COPY.unsupported.title}>
          <div className="flex flex-col gap-2 text-sm">
            <p className="m-0">{COPY.unsupported.line}</p>
            {guide}
          </div>
        </PageSection>
      )}
      <DeviceKeys
        scope="browser:read"
        isOwnKey={isBrowserKey}
        copy={COPY.keys}
        inputId="new-browser-name"
        canCreate={supported}
        secretFor={(key) => connectionCode(window.location.origin, key)}
        modalHint={COPY.keys.codeHint}
      />
    </>
  );
}
