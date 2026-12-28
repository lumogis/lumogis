// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1058 — the words of the signed-out starting page. It shows no server data; the
// command is a static string naming a Compose service, with no secret in it.

import { docUrl } from "./docLinks";

export const STARTUP_HELP_URL = docUrl(
  "docs/guides/troubleshooting.md",
  "lumogis-did-not-start-a-data-folder-does-not-look-right",
);

export const STARTUP_COPY = {
  starting: "Lumogis is still starting. This page will continue on its own.",
  stalledTitle: "Lumogis has not started yet.",
  stalledBody:
    "Its log says why. A common reason is a folder Lumogis keeps your data in that is not in place, for example a disk that is not plugged in or not mounted yet. A wrong setting in .env can also stop it. Right after an update or a restart of the computer it can take a few minutes more. This page keeps checking and continues when Lumogis starts.",
  logIntro: "On the computer that runs Lumogis, in the folder you installed it in, this command shows the reason:",
  logCommand: "docker compose logs orchestrator | tail -20",
  helpLink: "What to check",
  offline: "This device is not connected to a network, so it cannot reach Lumogis. This page continues when it can.",
} as const;
