// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis

import { PageSection, Row } from "../../components/page/PageSection";
import { InfoTip } from "../../components/page/InfoTip";
import { ThemeToggle } from "../../components/ThemeToggle";
import { Switch } from "../../components/ui/switch";
import { help } from "../../copy/help";
import { useFollowUpsShown } from "../../design/followUpsShown";
import { useThinkingShown } from "../../design/thinkingShown";

const THINKING_LABEL = "Show the model's thinking";
const FOLLOW_UPS_LABEL = "Suggest follow-up questions";

export function MeAppearanceView(): JSX.Element {
  const [thinkingShown, setThinkingShown] = useThinkingShown();
  const [followUpsOn, setFollowUpsOn] = useFollowUpsShown();
  return (
    <>
      <PageSection
        title="Colour theme"
        description="Choose how Lumogis looks on this device. System follows your operating system preference."
      >
        <dl className="m-0">
          <Row label="Theme">
            {/* The pill toggle (ToggleGroup via SegmentedControl) stays as it was. */}
            <ThemeToggle variant="segment" />
          </Row>
        </dl>
      </PageSection>
      <PageSection title="Chat" description="Choices for chats on this device.">
        <dl className="m-0">
          <Row label={THINKING_LABEL}>
            <span className="inline-flex items-center gap-2">
              <Switch
                checked={thinkingShown}
                onCheckedChange={(on: boolean) => setThinkingShown(on)}
                aria-label={THINKING_LABEL}
              />
              <InfoTip about="the model's thinking">{help.thinking.about}</InfoTip>
            </span>
          </Row>
          <Row label={FOLLOW_UPS_LABEL}>
            <span className="inline-flex items-center gap-2">
              <Switch
                checked={followUpsOn}
                onCheckedChange={(on: boolean) => setFollowUpsOn(on)}
                aria-label={FOLLOW_UPS_LABEL}
              />
              <InfoTip about="follow-up suggestions">{help.followUps.about}</InfoTip>
            </span>
          </Row>
        </dl>
      </PageSection>
    </>
  );
}
