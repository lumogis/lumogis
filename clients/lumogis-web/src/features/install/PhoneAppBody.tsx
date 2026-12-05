// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — the shared body of the tour's phone step and Settings → Phone app. Behaviour is a
// matrix on the device (see the plan): a desktop shows a QR code of the address a phone should
// open; an iPhone shows Add-to-Home-Screen steps; an Android phone with an install prompt shows
// an Install button. The tour variant never renders an input and writes nothing but the
// handoff's own tour completion.

import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";

import { detectSecureAddress } from "../../api/secureAddress";
import { isLoopbackHost } from "../../api/invites";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { LazyPhoneQr } from "../../components/PhoneQrLazy";
import { RichText } from "../../components/RichText";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { REMOTE_ACCESS_DOC_URL } from "../../copy/docLinks";
import { INSTALL_COPY } from "../../copy/install";
import { useInstallState } from "../../pwa/install/useInstallState";
import { usePhoneAddress } from "../../pwa/install/usePhoneAddress";
import { isSecurePageOrigin } from "../../pwa/secureAddressCheck";
import { IosSteps } from "./IosSteps";
import { PhoneAddressForm } from "./PhoneAddressForm";

export type PhoneAppBodyProps =
  | { variant: "tour"; onHandoff: (to: "/settings/phone") => void; busy: boolean }
  | { variant: "page" };

const MUTED = "m-0 text-sm text-muted-foreground";
const LINK = "text-accent-text underline underline-offset-2";

export function PhoneAppBody(props: PhoneAppBodyProps): JSX.Element {
  // Two thin wrappers so the tour never pulls in the page's detect mutation (and its query client).
  return props.variant === "page" ? <PageBody /> : <TourBody {...props} />;
}

const NO_DETECT: DetectView = { detecting: false, detectFailed: false };

function TourBody(props: Extract<PhoneAppBodyProps, { variant: "tour" }>): JSX.Element {
  const pa = usePhoneAddress();
  return <Body {...props} pa={pa} detect={NO_DETECT} />;
}

function PageBody(): JSX.Element {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  const pa = usePhoneAddress({ refetchOnMount: "always" });
  const { address } = pa;

  // R7 / R12: for an admin on a page whose computer address nobody knows, ask Core to look it up
  // ONCE per page mount. It lives here, not in the form, because this stays mounted while the
  // form opens and closes. Errors are swallowed (409 busy, 403, 5xx, offline): the field works.
  const detect = useMutation({
    mutationFn: () => detectSecureAddress(client),
    // Returned, so `isPending` lasts until the re-resolve lands (no "couldn't find it" flash).
    onSettled: () => pa.refresh(),
  });
  const detectFired = useRef(false);
  const [detectAttempted, setDetectAttempted] = useState(false);
  const { mutate: runDetect } = detect;
  // Not on a placeholder: right after sign-in the first answer was resolved for "no admin yet" and
  // says lanUnknown, which the admin's own answer may contradict.
  const mayDetect =
    isAdmin && pa.status === "ready" && !pa.isPlaceholder && address.lanUnknown && !address.detectionCannotWork;
  useEffect(() => {
    if (!mayDetect || detectFired.current) return;
    detectFired.current = true;
    setDetectAttempted(true);
    runDetect();
  }, [mayDetect, runDetect]);

  return (
    <Body
      variant="page"
      pa={pa}
      detect={{
        detecting: detect.isPending,
        detectFailed: detectAttempted && !detect.isPending && address.lanUnknown,
        onDetectAgain: address.detectionCannotWork ? undefined : () => runDetect(),
      }}
    />
  );
}

type BodyProps = PhoneAppBodyProps & { pa: ReturnType<typeof usePhoneAddress>; detect: DetectView };

function Body(props: BodyProps): JSX.Element {
  const isPage = props.variant === "page";
  const { pa } = props;
  const { platform, canPrompt, promptInstall } = useInstallState();
  const isAdmin = useUser()?.role === "admin";
  const navigate = useNavigate();
  const { address } = pa;
  const loopbackPage = isLoopbackHost(window.location.hostname);
  const plainPage = !isSecurePageOrigin();

  const standalonePhone = platform.standalone && platform.os !== "desktop";

  let main: JSX.Element | null;
  if (standalonePhone) {
    main = <p className="m-0 text-sm">{INSTALL_COPY.installedHere}</p>;
  } else if (platform.os === "desktop") {
    main = <DesktopQr {...props} loopbackPage={loopbackPage} />;
  } else if (platform.os === "other") {
    main = canPrompt ? (
      <InstallButton onClick={() => void promptInstall()} />
    ) : (
      <p className="m-0 text-sm">{INSTALL_COPY.otherSteps}</p>
    );
  } else if (canPrompt) {
    main = <InstallButton onClick={() => void promptInstall()} />;
  } else if (platform.os === "ios") {
    main = (
      <div className="flex flex-col gap-3">
        {plainPage && address.secureAddress ? <OpenSecure url={address.secureAddress} /> : null}
        <IosSteps browser={platform.browser} />
      </div>
    );
  } else if (plainPage && address.secureAddress) {
    main = <OpenSecure url={address.secureAddress} />;
  } else if (plainPage) {
    main = (
      <p className="m-0 text-sm">
        <RichText text={INSTALL_COPY.androidPlainShortcut} />
      </p>
    );
  } else {
    main = <p className="m-0 text-sm">{INSTALL_COPY.otherSteps}</p>;
  }

  return (
    <div className="flex flex-col gap-4">
      {main}
      {plainPage && !standalonePhone ? (
        <div className="flex flex-col gap-1">
          <p className={MUTED}>{INSTALL_COPY.httpsLine}</p>
          {isAdmin ? (
            isPage ? (
              <Button
                type="button"
                variant="link"
                className="h-auto justify-start p-0 text-left whitespace-normal"
                onClick={() => navigate("/settings/home-address")}
              >
                <RichText text={INSTALL_COPY.homeAddressLink} />
              </Button>
            ) : (
              <p className={MUTED}>
                <RichText text={INSTALL_COPY.homeAddressLink} />
              </p>
            )
          ) : null}
          <p className="m-0 text-sm">
            <a href={REMOTE_ACCESS_DOC_URL} target="_blank" rel="noopener noreferrer" className={LINK}>
              {INSTALL_COPY.remoteAccessLink}
            </a>
          </p>
        </div>
      ) : null}
    </div>
  );
}

function InstallButton({ onClick }: { onClick: () => void }): JSX.Element {
  return (
    <div>
      <Button type="button" onClick={onClick}>
        {INSTALL_COPY.installButton}
      </Button>
    </div>
  );
}

function OpenSecure({ url }: { url: string }): JSX.Element {
  return (
    <div className="flex flex-col gap-1">
      <p className="m-0 text-sm">
        <a href={url} className={LINK}>
          {INSTALL_COPY.openSecure}
        </a>
      </p>
      <p className={MUTED}>{INSTALL_COPY.signInAgain}</p>
    </div>
  );
}

interface DetectView {
  detecting: boolean;
  detectFailed: boolean;
  onDetectAgain?: () => void;
}

function DesktopQr(props: BodyProps & { loopbackPage: boolean }): JSX.Element {
  const { pa, loopbackPage, detect } = props;
  const { address, effectiveUrl, usePlain } = pa;
  const isPage = props.variant === "page";

  if (pa.status === "pending") {
    return (
      <p role="status" className={MUTED}>
        {INSTALL_COPY.finding}
      </p>
    );
  }

  const shownSource = usePlain && address.plainAlternative ? address.plainAlternativeSource : address.source;
  const typedOrFound = shownSource === "stored" || shownSource === "admin-prefill";
  const showNameLine = address.hostIsName && (address.source !== "secure-address" || usePlain);

  return (
    <div className="flex flex-col gap-3">
      {effectiveUrl !== null ? (
        <>
          <LazyPhoneQr url={effectiveUrl} />
          <p className="m-0 text-sm">{INSTALL_COPY.scanLine}</p>
          {address.source === "secure-address" ? (
            <div className="flex flex-col gap-2">
              <p className={MUTED}>{INSTALL_COPY.secureFallback}</p>
              {address.plainAlternative ? (
                <div className="flex items-center gap-3">
                  <Switch id="phone-use-plain" checked={usePlain} onCheckedChange={(c) => pa.setUsePlain(c)} />
                  <Label htmlFor="phone-use-plain" className="font-normal">
                    {INSTALL_COPY.usePlainSwitch}
                  </Label>
                </div>
              ) : null}
            </div>
          ) : null}
          {typedOrFound ? <p className={MUTED}>{INSTALL_COPY.pinnedHedge}</p> : null}
          {showNameLine ? <p className={MUTED}>{INSTALL_COPY.hostIsNameLine}</p> : null}
        </>
      ) : null}

      {effectiveUrl === null && !isPage ? (
        <div className="flex flex-col gap-2">
          <p className="m-0 text-sm">{INSTALL_COPY.tourNoAddress}</p>
          {props.variant === "tour" ? (
            <div>
              <Button
                type="button"
                variant="outline"
                className="h-auto whitespace-normal py-2 text-left"
                disabled={props.busy}
                onClick={() => props.onHandoff("/settings/phone")}
              >
                {INSTALL_COPY.findAddressButton}
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}

      {isPage && loopbackPage ? (
        <PhoneAddressForm
          address={address}
          saveTyped={pa.saveTyped}
          clearTyped={pa.clearTyped}
          detecting={detect.detecting}
          detectFailed={detect.detectFailed}
          onDetectAgain={detect.onDetectAgain}
          defaultOpen={effectiveUrl === null}
        />
      ) : null}
    </div>
  );
}
