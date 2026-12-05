// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-988 — Settings → Phone app. LUM-978's Shortcut section becomes a second <PageSection>
// sibling here, not a second page.

import type { JSX } from "react";

import { PageSection } from "@/components/page/PageSection";
import { INSTALL_COPY } from "../../copy/install";
import { useOnboardingArrivalFocus } from "../onboarding/useOnboardingArrivalFocus";
import { useSettingsHeading } from "../settings/settingsHeading";
import { PhoneAppBody } from "./PhoneAppBody";

export function PhoneAppView(): JSX.Element {
  // The tour's "Find my computer's address" handoff lands on the Settings frame's title.
  useOnboardingArrivalFocus(useSettingsHeading());
  return (
    <PageSection title={INSTALL_COPY.pageSection}>
      <PhoneAppBody variant="page" />
    </PageSection>
  );
}
