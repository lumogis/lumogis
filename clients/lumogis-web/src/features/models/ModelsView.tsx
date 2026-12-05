// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models (LUM-1061, LUM-1045 D2): one page for the household
// default model, the models on this computer, online or local AI with its keys,
// and (admins) answer ratings and better search ranking. Composed from existing
// views; the page itself decides only what each role sees.

import { useQuery } from "@tanstack/react-query";
import { useRef, type Ref } from "react";

import { fetchMePrivacyMode } from "../../api/privacyMode";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { AdminPrivacyModeView } from "../admin/AdminPrivacyModeView";
import { AdminSearchSettingsView } from "../admin/AdminSearchSettingsView";
import { AnswerRatingsCard } from "../admin/AnswerRatingsCard";
import { MeLlmProvidersView } from "../me/MeLlmProvidersView";
import { MePrivacyModeView } from "../me/MePrivacyModeView";
import { useOnboardingArrivalFocus } from "../onboarding/useOnboardingArrivalFocus";
import { DefaultModelBlock } from "./DefaultModelBlock";
import { LocalModelsBlock } from "./LocalModelsBlock";

export const LOCAL_ONLY_SENTENCE = "Your household uses AI on this computer only.";

function SectionHeading({ id, children, headingRef }: { id: string; children: string; headingRef?: Ref<HTMLHeadingElement> }): JSX.Element {
  return (
    <h2 id={id} ref={headingRef} tabIndex={headingRef ? -1 : undefined} className="m-0 mt-2 text-lg font-semibold outline-none">
      {children}
    </h2>
  );
}

/** Online AI: the household's choice and this person's keys (keys are per person). */
function OnlineAiBlock({ isAdmin }: { isAdmin: boolean }): JSX.Element {
  const { client } = useAuth();
  // LUM-1009 tour hand-off ("Choose local or online AI") lands here; the key form may not be mounted.
  const headingRef = useRef<HTMLHeadingElement>(null);
  useOnboardingArrivalFocus(headingRef);
  const q = useQuery({
    queryKey: ["me", "privacy-mode"],
    queryFn: () => fetchMePrivacyMode(client),
  });
  const allowCloud = q.data?.instance.privacy_effective === "allow_cloud";

  let body: JSX.Element;
  if (isAdmin) {
    body = (
      <>
        <AdminPrivacyModeView />
        {allowCloud ? <MeLlmProvidersView /> : null}
      </>
    );
  } else if (q.isPending) {
    body = (
      <LoadingPlaceholder label="Loading…">
        <SkeletonText lines={2} />
      </LoadingPlaceholder>
    );
  } else if (q.data && !allowCloud) {
    body = <p className="m-0 text-sm">{LOCAL_ONLY_SENTENCE}</p>;
  } else {
    // Loaded with online allowed, or the read failed (MePrivacyModeView shows its own error).
    body = (
      <>
        <MePrivacyModeView />
        {allowCloud ? <MeLlmProvidersView /> : null}
      </>
    );
  }
  return (
    <section aria-labelledby="models-online-ai" className="flex flex-col gap-2">
      <SectionHeading id="models-online-ai" headingRef={headingRef}>
        Online AI
      </SectionHeading>
      {body}
    </section>
  );
}

export function ModelsView(): JSX.Element {
  const user = useUser();
  const { client } = useAuth();
  const isAdmin = user?.role === "admin";
  return (
    <div className="flex flex-col gap-2" data-testid="models-view">
      <DefaultModelBlock isAdmin={isAdmin} />
      <LocalModelsBlock isAdmin={isAdmin} />
      {isAdmin ? <AnswerRatingsCard client={client} /> : null}
      <OnlineAiBlock isAdmin={isAdmin} />
      {/* Titled "Better search ranking" by the view itself. */}
      {isAdmin ? <AdminSearchSettingsView /> : null}
    </div>
  );
}
