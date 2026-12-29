// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Notices about the whole app, at the top of the page (LUM-993 Pass 2a): a speaker waiting for
// a yes (LUM-907), offline,
// "this Lumogis has a secure address", a missing or slow AI model (LUM-1085), and the start-up AI model download (LUM-1009: its
// progress is app-wide, so a household sees it wherever it opened Lumogis). Page-specific
// notices (chat service degradation) stay on their page.

import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { ModelDownloadStatus } from "../../features/setup/ModelDownloadStatus";
import { OfflineBanner } from "../OfflineBanner";
import { SecureAddressNotice } from "../SecureAddressNotice";
import { ModelNotice } from "./ModelNotice";
import { SpeakerRequestLine } from "./SpeakerRequestLine";

export function ShellBanners({ onNavigate }: { onNavigate?: (href: string) => void }): JSX.Element {
  const online = useOnlineStatus();
  return (
    <div className="flex flex-col gap-2 empty:hidden [&:not(:empty)]:mb-4">
      <SpeakerRequestLine onNavigate={onNavigate} />
      <OfflineBanner visible={!online} />
      <ModelDownloadStatus variant="banner" />
      <SecureAddressNotice />
      <ModelNotice onNavigate={onNavigate} />
    </div>
  );
}
