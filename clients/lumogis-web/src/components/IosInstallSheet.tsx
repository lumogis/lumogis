// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// LUM-988 — iPhone and iPad have no install prompt, so Lumogis offers its own, once: a bottom
// sheet that says how to add it to the Home Screen. Rules that keep it from nagging:
//   - only in an iOS browser (never in the installed app), after the tour is over;
//   - `delayMs` after it first becomes eligible (never at first paint), and the "may it show"
//     record is read WHEN THE TIMER FIRES, so a snooze written right after the tour still wins;
//   - not on a browser that just ran the tour (OnboardingGate writes a snooze), "Not now" = 14
//     days, "Don't show again" = never, following "Open the secure address" = 14 days;
//   - not while the secure-address notice is showing (R10): the notice already says "open the
//     secure address"; one prompt, not two. Decided once per page view.
// Safari cannot tell that Lumogis is already on the Home Screen, so the sheet can come back
// after its snooze; the "Already added it?" line is the way out (known limit).

import { useEffect, useState, type JSX } from "react";

import { useAuth } from "../auth/AuthProvider";
import { INSTALL_COPY } from "../copy/install";
import { IosSteps } from "../features/install/IosSteps";
import { useOnboardingStatus } from "../features/onboarding/useOnboardingStatus";
import { never, sheetAllowed, snooze } from "../pwa/install/dismissal";
import { useInstallState } from "../pwa/install/useInstallState";
import { usePhoneAddress } from "../pwa/install/usePhoneAddress";
import { isSecurePageOrigin } from "../pwa/secureAddressCheck";
import { secureAddressNoticeDismissedFor } from "../pwa/secureAddressDismissal";
import { Button, buttonVariants } from "./ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "./ui/sheet";

type Decision = "waiting" | "open" | "blocked" | "closed";

export function IosInstallSheet({ delayMs = 3000 }: { delayMs?: number }): JSX.Element | null {
  const { client } = useAuth();
  const { platform } = useInstallState();
  const { query } = useOnboardingStatus(client);
  const completedAt = query.data?.completed_at;
  const eligible =
    platform.os === "ios" && !platform.standalone && typeof completedAt === "string" && completedAt !== "";

  const pa = usePhoneAddress({ enabled: eligible });
  const [timerFired, setTimerFired] = useState(false);
  const [decision, setDecision] = useState<Decision>("waiting");

  // The timer starts when the sheet becomes eligible, not at mount; storage is read when it fires.
  useEffect(() => {
    if (!eligible) return;
    const timer = window.setTimeout(() => {
      if (sheetAllowed()) setTimerFired(true);
    }, delayMs);
    return () => window.clearTimeout(timer);
  }, [eligible, delayMs]);

  // Once the timer fired and the address is known, decide for this page view and keep it.
  const secure = pa.address.secureAddress;
  useEffect(() => {
    if (!timerFired || pa.status !== "ready" || decision !== "waiting") return;
    setDecision(secure !== null && !secureAddressNoticeDismissedFor(secure) ? "blocked" : "open");
  }, [timerFired, pa.status, secure, decision]);

  if (!eligible || decision !== "open") return null;

  const plainPage = !isSecurePageOrigin();
  const close = (how: "snooze" | "never") => {
    if (how === "never") never();
    else snooze();
    setDecision("closed");
  };

  return (
    <Sheet open onOpenChange={(next) => (next ? undefined : close("snooze"))}>
      <SheetContent
        side="bottom"
        showCloseButton={false}
        data-testid="lumogis-ios-install-sheet"
        // The bottom sheet is `h-auto` with no cap: on an iPhone SE, in landscape or at large text the
        // footer buttons must stay reachable.
        className="max-h-[85dvh] gap-0 overflow-y-auto rounded-t-xl pb-[max(1rem,env(safe-area-inset-bottom))]"
      >
        <SheetHeader className="pb-2">
          <SheetTitle>{INSTALL_COPY.sheetTitle}</SheetTitle>
          <SheetDescription>{INSTALL_COPY.sheetLine}</SheetDescription>
        </SheetHeader>
        <div className="flex flex-col gap-3 px-4 pb-3">
          {plainPage && secure ? (
            <>
              <div className="flex flex-col gap-1">
                <a
                  href={secure}
                  className={buttonVariants({ className: "w-full no-underline" })}
                  // The browser leaves this page: remember before it does.
                  onClick={() => snooze()}
                >
                  {INSTALL_COPY.openSecure}
                </a>
                <p className="m-0 text-sm text-muted-foreground">{INSTALL_COPY.signInAgain}</p>
              </div>
              <details>
                <summary className="cursor-pointer text-sm font-medium">{INSTALL_COPY.orAddThis}</summary>
                <div className="pt-2">
                  <IosSteps browser={platform.browser} />
                </div>
              </details>
            </>
          ) : (
            <>
              <IosSteps browser={platform.browser} />
              {plainPage ? <p className="m-0 text-sm text-muted-foreground">{INSTALL_COPY.sheetPlainLine}</p> : null}
            </>
          )}
          <p className="m-0 text-xs text-muted-foreground">{INSTALL_COPY.alreadyAdded}</p>
        </div>
        <SheetFooter className="flex-row justify-end gap-2 px-4">
          <Button type="button" variant="ghost" onClick={() => close("never")}>
            {INSTALL_COPY.dontShowAgain}
          </Button>
          <Button type="button" variant="outline" onClick={() => close("snooze")}>
            {INSTALL_COPY.notNow}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
