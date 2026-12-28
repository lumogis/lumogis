// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 — sending things to Lumogis from other apps: the iPhone Shortcut and its phone keys,
// Android's share menu, and the bookmark for a computer's browser.

import { useCallback, type JSX, type MouseEvent } from "react";

import { PageSection } from "@/components/page/PageSection";
import { buttonVariants } from "@/components/ui/button";
import { RichText } from "../../components/RichText";
import { SHARE_BROWSER_DOC_URL, SHARE_IPHONE_DOC_URL } from "../../copy/docLinks";
import { notifyInfo } from "../../copy/feedback";
import { SHARE_COPY } from "../../copy/share";
import { useInstallState } from "../../pwa/install/useInstallState";
import { bookmarkletHref } from "./bookmarklet";
import { PhoneKeys } from "./PhoneKeys";

const LINK = "text-accent-text underline underline-offset-2";

function DocLink({ href, children }: { href: string; children: string }): JSX.Element {
  return (
    <p className="m-0 text-sm">
      <a href={href} target="_blank" rel="noopener noreferrer" className={LINK}>
        {children}
      </a>
    </p>
  );
}

function Bookmarklet(): JSX.Element {
  // React refuses `javascript:` links it renders itself, so the address is set on the element.
  const setHref = useCallback((el: HTMLAnchorElement | null) => {
    el?.setAttribute("href", bookmarkletHref(window.location.origin));
  }, []);
  const onClick = (e: MouseEvent): void => {
    e.preventDefault();
    notifyInfo(SHARE_COPY.browser.clicked);
  };
  return (
    <a ref={setHref} draggable onClick={onClick} className={buttonVariants({ variant: "outline" })}>
      {SHARE_COPY.browser.button}
    </a>
  );
}

export function ShareSections(): JSX.Element {
  const { os } = useInstallState().platform;
  const { iphone, android, browser } = SHARE_COPY;
  return (
    <>
      {os !== "android" ? (
        <PageSection title={iphone.title} description={iphone.description}>
          <div className="flex flex-col gap-3">
            <ol className="m-0 flex list-decimal flex-col gap-1 pl-5 text-sm">
              {iphone.steps.map((step, i) => (
                <li key={i}>
                  <RichText text={step} />
                </li>
              ))}
            </ol>
            <DocLink href={SHARE_IPHONE_DOC_URL}>{iphone.guide}</DocLink>
          </div>
        </PageSection>
      ) : null}
      {/* On every device: a lost iPhone's key is revoked from whatever is at hand. */}
      <PhoneKeys />
      {os !== "ios" ? (
        <PageSection title={android.title}>
          <div className="flex flex-col gap-2 text-sm">
            <p className="m-0">
              <RichText text={android.line} />
            </p>
            <p className="m-0 text-muted-foreground">{android.update}</p>
          </div>
        </PageSection>
      ) : null}
      {os === "desktop" ? (
        <PageSection title={browser.title} description={browser.description}>
          <div className="flex flex-col items-start gap-3">
            <Bookmarklet />
            <p className="m-0 text-sm">
              <RichText text={browser.drag} />
            </p>
            <DocLink href={SHARE_BROWSER_DOC_URL}>{browser.guide}</DocLink>
          </div>
        </PageSection>
      ) : null}
    </>
  );
}
