// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Privacy (LUM-1092): admins set the household's privacy level; members see
// the household's level and choose a stricter one for themselves. At the cleaned level each member
// also finds their health choice and the household's names to hide. Composed only.

import type { JSX } from "react";
import { useSearchParams } from "react-router-dom";

import { useUser } from "../../auth/AuthProvider";
import { AdminPrivacyModeView } from "../admin/AdminPrivacyModeView";
import { HealthOnlineChoice } from "../me/HealthOnlineChoice";
import { HiddenNamesCard } from "../me/HiddenNamesCard";
import { MePrivacyModeView } from "../me/MePrivacyModeView";
import { TURN_ONLINE_AI_ON_PARAM } from "../_shared/privacyBlockCopy";
import { useOnboardingArrivalFocus } from "../onboarding/useOnboardingArrivalFocus";
import { useSettingsHeading } from "../settings/settingsHeading";

export function PrivacyView(): JSX.Element {
  // The tour's "Choose local or online AI" hand-off lands on the Settings frame's title.
  useOnboardingArrivalFocus(useSettingsHeading());
  const user = useUser();
  const [params] = useSearchParams();
  return (
    <>
      {user?.role === "admin" ? (
        <AdminPrivacyModeView turnOnlineAiOn={params.has(TURN_ONLINE_AI_ON_PARAM)} />
      ) : (
        <MePrivacyModeView />
      )}
      <HealthOnlineChoice />
      <HiddenNamesCard />
    </>
  );
}
