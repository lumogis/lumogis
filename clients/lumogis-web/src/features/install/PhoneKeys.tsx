// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 — phone keys: MCP tokens with the `capture:write` scope, which only save notes.

import type { JSX } from "react";

import { isLoopbackHost } from "../../api/invites";
import { SHARE_COPY } from "../../copy/share";
import { usePhoneAddress } from "../../pwa/install/usePhoneAddress";
import { isPhoneKey } from "../me/mcpTokenDisplay";
import { DeviceKeys } from "./DeviceKeys";

const COPY = {
  ...SHARE_COPY.keys,
  revoke: "Revoke",
  revoked: "Phone key revoked.",
  loading: "Loading your phone keys…",
  doing: { create: "create the phone key", revoke: "revoke the phone key", load: "load your phone keys" },
};

export function PhoneKeys(): JSX.Element {
  const { effectiveUrl } = usePhoneAddress();
  // "localhost" means the phone itself on a phone, so it is never offered as the address.
  const address = effectiveUrl ?? (isLoopbackHost(window.location.hostname) ? null : window.location.origin);
  return (
    <DeviceKeys
      scope="capture:write"
      isOwnKey={isPhoneKey}
      copy={COPY}
      inputId="new-phone-key-name"
      modalBanner={
        address ? (
          <p className="m-0 text-sm">
            {COPY.addressLabel}: <span className="font-mono break-all">{address}</span>
          </p>
        ) : null
      }
    />
  );
}
