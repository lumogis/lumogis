// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-282 / LUM-1009 — where focus lands after the onboarding tour hands off to a page.
// Moved verbatim out of SourcesView so every handoff target (Sources, Library, AI models)
// uses ONE implementation; a third copy would be the LUM-813 trap.

import { useEffect, useRef, type RefObject } from "react";
import { useLocation, useNavigate } from "react-router-dom";

/**
 * Focus `headingRef` once, when the page was reached from the tour's handoff
 * (`navigate(to, { state: { fromOnboarding: true } })`). Does nothing on an ordinary visit.
 * Pass `null` when the page has no heading of its own to receive focus.
 */
export function useOnboardingArrivalFocus(
  headingRef: RefObject<HTMLElement | null> | null,
): void {
  // LUM-282. The onboarding handoff closes its modal by NAVIGATING to the page, and
  // `ModalFrame`'s focus restoration (`prev?.isConnected && prev.focus()`) was
  // written for same-page dismissal: after a route change the element it wants
  // to restore is disconnected, the guard fails, and focus falls to <body>. A
  // keyboard or screen-reader user would get no landing point at the most
  // consequential click in that flow.
  //
  // Gated on the navigation state so an ordinary visit does not
  // steal focus — this only fires for the arrival the handoff creates.
  const navigate = useNavigate();
  const { pathname, state } = useLocation();
  const fromOnboarding = (state as { fromOnboarding?: boolean } | null)?.fromOnboarding === true;
  const focusLandedRef = useRef(false);

  // Scrub the flag once it has been used. `location.state` belongs to the
  // HISTORY ENTRY, not to the visit: leaving it set means that every later
  // return to this entry — Back from anywhere, forward again, a restored
  // session — remounts this view with a fresh `focusedRef` and the same
  // `fromOnboarding: true`, and yanks focus to the heading away from wherever
  // the user had put it. The handoff is a one-time arrival; the state should be
  // too. `replace` so this does not grow the history stack.
  useEffect(() => {
    if (fromOnboarding) navigate(pathname, { replace: true, state: null });
  }, [fromOnboarding, navigate, pathname]);
  useEffect(() => {
    // Latch success, not attempt — otherwise a failed first try blocks later
    // retries.
    if (!fromOnboarding || focusLandedRef.current) return;
    // VERIFY, don't assume. When we arrive from the onboarding handoff the
    // modal that sent us is usually STILL MOUNTED: `navigate` runs on a
    // microtask after the completion resolves, while the gate only unmounts
    // the modal a macrotask later (query-core's notifyManager defers observer
    // notification). Until it does, `ModalFrame` holds `inert` on `#root` —
    // and an inert subtree cannot take focus, so this first call is a
    // spec-compliant no-op in a real browser. Focus would then sit on the
    // handoff button until that unmounts, and land on <body>.
    //
    // The lift and this retry are BOTH `setTimeout(0)` work — order is not
    // guaranteed — so one macrotask is not always enough. A short chain is.
    //
    // jsdom does NOT enforce inert (measured: focus succeeds inside an inert
    // subtree), so no unit test in this repo can catch that without mocking.
    // The Playwright case in `onboarding_dismiss_persists.spec.ts` is the one
    // that can.
    const tryFocus = (attemptsLeft: number) => {
      const node = headingRef?.current;
      if (focusLandedRef.current || !node || !node.isConnected) return;
      node.focus();
      if (document.activeElement === node) {
        focusLandedRef.current = true;
        return;
      }
      if (attemptsLeft <= 0) return;
      window.setTimeout(() => tryFocus(attemptsLeft - 1), 0);
    };
    tryFocus(3);
  }, [fromOnboarding, headingRef]);
}
