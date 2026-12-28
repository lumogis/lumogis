// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → AI models (LUM-1061, LUM-1045 D2): one page for the household
// default model, the models on this computer, the keys for online AI, and (admins)
// answer ratings and better search ranking. The privacy level is on Settings → Privacy
// (LUM-1092). Composed from existing views; the page itself decides only what each role sees.

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { fetchMePrivacyMode } from "../../api/privacyMode";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { AdminSearchSettingsView } from "../admin/AdminSearchSettingsView";
import { AnswerRatingsCard } from "../admin/AnswerRatingsCard";
import { MeLlmProvidersView } from "../me/MeLlmProvidersView";
import { DefaultModelBlock } from "./DefaultModelBlock";
import { LocalModelsBlock } from "./LocalModelsBlock";
import { StandardModelBlock } from "./StandardModelBlock";
import { useModelPull } from "./useModelPull";

function SectionHeading({ id, children }: { id: string; children: string }): JSX.Element {
  return (
    <h2 id={id} className="m-0 mt-2 text-lg font-semibold">
      {children}
    </h2>
  );
}

/** Online AI: this person's keys (keys are per person). The level itself is on Settings → Privacy. */
function OnlineAiBlock(): JSX.Element {
  const { client } = useAuth();
  const q = useQuery({
    queryKey: ["me", "privacy-mode"],
    queryFn: () => fetchMePrivacyMode(client),
  });
  // The cleaned level needs a key too (LUM-1125).
  const level = q.data?.instance.privacy_effective;
  const takesKeys = level === "allow_cloud" || level === "allow_cleaned";

  return (
    <section aria-labelledby="models-online-ai" className="flex flex-col gap-2">
      <SectionHeading id="models-online-ai">Online AI</SectionHeading>
      <p className="m-0 text-sm">
        Whether online AI can be used is set by the privacy level in{" "}
        <Link to="/settings/privacy" className="underline">
          Settings → Privacy
        </Link>
        .
      </p>
      {takesKeys ? <MeLlmProvidersView /> : null}
    </section>
  );
}

/** The two admin blocks share one download, so its progress shows in one place. */
function AdminModelBlocks(): JSX.Element {
  const pull = useModelPull();
  return (
    <>
      <StandardModelBlock pull={pull} />
      <LocalModelsBlock isAdmin pull={pull} />
    </>
  );
}

export function ModelsView(): JSX.Element {
  const user = useUser();
  const { client } = useAuth();
  const isAdmin = user?.role === "admin";
  return (
    <div className="flex flex-col gap-2" data-testid="models-view">
      <DefaultModelBlock isAdmin={isAdmin} />
      {isAdmin ? <AdminModelBlocks /> : <LocalModelsBlock isAdmin={false} />}
      {isAdmin ? <AnswerRatingsCard client={client} /> : null}
      <OnlineAiBlock />
      {/* Titled "Better search ranking" by the view itself. */}
      {isAdmin ? <AdminSearchSettingsView /> : null}
    </div>
  );
}
