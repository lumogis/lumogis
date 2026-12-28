// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — Settings → Phone app, with the ways to send things to Lumogis below it (LUM-978).

import type { JSX } from "react";

import { PageSection } from "@/components/page/PageSection";
import { INSTALL_COPY } from "../../copy/install";
import { useOnboardingArrivalFocus } from "../onboarding/useOnboardingArrivalFocus";
import { useSettingsHeading } from "../settings/settingsHeading";
import { PhoneAppBody } from "./PhoneAppBody";
import { ShareSections } from "./ShareSections";

export function PhoneAppView(): JSX.Element {
  // The tour's "Find my computer's address" handoff lands on the Settings frame's title.
  useOnboardingArrivalFocus(useSettingsHeading());
  return (
    <>
      <PageSection title={INSTALL_COPY.pageSection}>
        <PhoneAppBody variant="page" />
      </PageSection>
      <ShareSections />
    </>
  );
}
