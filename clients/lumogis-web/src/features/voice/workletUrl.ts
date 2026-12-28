// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One line, so Vitest can mock this module instead of resolving Vite's `?worker&url` suffix.
import workletUrl from "./endpointing.worklet.ts?worker&url";

export default workletUrl;
